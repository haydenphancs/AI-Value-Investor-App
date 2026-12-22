"""The narration clock and the offline-progress keepsake, EXECUTED (Books deep check, 2026-12-21).

1. `Core/Utilities/AudioClock.swift` — every narration time label goes through it: the book page's
   "Listen Now 23:28", the core timeline's start times, the full player's elapsed / remaining pair,
   the mini player's "M:SS Remaining..." and an episode's duration. Found: elapsed + remaining one
   second short of the book ("0:10" + "-23:17" under "23:28"), book 10 at "62:10" on the page and
   "1:02:10" in the player, and `Int(_:)` trapping on a NaN duration.
2. `Services/EndedLearnProgress.swift` — completions that never reached the server, kept for the
   account that made them when its session ends. Found: ONE slot per device, so a second account's
   sign-out overwrote the first account's work and a second account's DELETION erased it.

Both are piped into `xcrun swift -` (no XCTest target; the `LessonNarrationPolicy` mechanism). The
keepsake runs against two stub stores and an in-memory `UserDefaults` stand-in that round-trips every
value through a property list, as the real one does. The expectations are written out case by case
from the bugs, not derived from the Swift. The call sites are pinned by source scans in
test_ios_learn_audio_engine.py and test_ios_investor_journey.py.

This runs the Swift compiler: take a build slot first (CLAUDE.md Machine safety). Skips without xcrun.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
CLOCK = IOS / "Core/Utilities/AudioClock.swift"
ENDED = IOS / "Services/EndedLearnProgress.swift"


def _run(src: str) -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=src, text=True, capture_output=True, timeout=240)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail("the Swift harness did not run to completion (the file probably stopped compiling "
                    f"standalone).\nstdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}")
    return proc.stdout


def _results(out: str) -> tuple[set[str], list[str]]:
    oks = {line.split("|", 1)[1] for line in out.splitlines() if line.startswith("ok|")}
    return oks, [line for line in out.splitlines() if line.startswith("FAIL|")]


_CHECK = r"""
var failures = 0
func check<T: Equatable>(_ name: String, _ got: T, _ expect: T) {
    if got == expect { print("ok|\(name)") }
    else { failures += 1; print("FAIL|\(name)|got=\(got)|expect=\(expect)") }
}
"""

# ── 1. The clock ─────────────────────────────────────────────────────────────

CLOCK_HARNESS = _CHECK + r"""
typealias C = AudioClock

// "M:SS" under an hour, "H:MM:SS" from an hour.
check("zero", C.label(seconds: 0), "0:00")
check("nine_seconds", C.label(seconds: 9), "0:09")
check("one_minute", C.label(seconds: 60), "1:00")
check("rich_dad_total", C.label(seconds: 1408), "23:28")
check("last_second_under_an_hour", C.label(seconds: 3599), "59:59")
check("one_hour", C.label(seconds: 3600), "1:00:00")
check("book_ten_total", C.label(seconds: 3730), "1:02:10")
check("ten_hours", C.label(seconds: 36_000), "10:00:00")
check("negative_seconds", C.label(seconds: -5), "0:00")
check("clamped_top", C.label(seconds: 1_000_000), "99:59:59")
check("int_max", C.label(seconds: Int.max), "99:59:59")
check("int_min", C.label(seconds: Int.min), "0:00")

// A media time: the fraction dropped; NaN and infinity read as 0 instead of trapping.
check("fraction_dropped", C.label(10.9), "0:10")
check("book_ten_media", C.label(3729.78), "1:02:09")
check("nan", C.label(Double.nan), "0:00")
check("infinity", C.label(Double.infinity), "0:00")
check("minus_infinity", C.label(-Double.infinity), "0:00")
check("negative_time", C.label(-3.2), "0:00")
check("huge_time", C.label(1e300), "99:59:59")
check("whole_nan", C.wholeSeconds(.nan), 0)
check("whole_fraction", C.wholeSeconds(1407.99), 1407)

// Remaining = whole total - whole elapsed, never below 0.
check("remaining_at_start", C.remainingSeconds(duration: 1408.37, currentTime: 0), 1408)
check("remaining_mid_fraction", C.remainingSeconds(duration: 1408.37, currentTime: 10.5), 1398)
check("remaining_at_end", C.remainingSeconds(duration: 1408.37, currentTime: 1408.37), 0)
check("remaining_past_end", C.remainingSeconds(duration: 100, currentTime: 250), 0)
check("remaining_nan_duration", C.remainingSeconds(duration: .nan, currentTime: 5), 0)
check("remaining_infinite_duration", C.remainingSeconds(duration: .infinity, currentTime: 5), 0)
check("remaining_nan_time", C.remainingSeconds(duration: 100, currentTime: .nan), 100)

// The bug: elapsed + remaining was one second short at every fractional playhead. Every quarter
// second of Rich Dad's real 1408.37 s must add up to the page's 23:28, and the two labels must change
// on the same tick.
var sumsOK = true, sameTick = true
var previous = (C.wholeSeconds(0), C.remainingSeconds(duration: 1408.37, currentTime: 0))
for quarter in 0...(4 * 1408) {
    let t = Double(quarter) / 4
    let now = (C.wholeSeconds(t), C.remainingSeconds(duration: 1408.37, currentTime: t))
    if now.0 + now.1 != 1408 { sumsOK = false; print("SUM|\(t)|\(now)") }
    if (now.0 != previous.0) != (now.1 != previous.1) { sameTick = false; print("TICK|\(t)") }
    previous = now
}
check("elapsed_plus_remaining_is_the_page_total", sumsOK, true)
check("both_labels_change_on_the_same_tick", sameTick, true)
check("page_and_player_agree_on_book_ten", C.label(seconds: 3730), C.label(3730.4))

print("DONE|\(failures)")
"""


@pytest.fixture(scope="module")
def clock_output() -> str:
    return _run(CLOCK.read_text() + "\n" + CLOCK_HARNESS)


def test_the_clock_is_foundation_only():
    raw = CLOCK.read_text()
    code = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("//"))
    assert "import Foundation" in code
    assert "import SwiftUI" not in code and "import UIKit" not in code, (
        "AudioClock must stay Foundation-only, or `xcrun swift -` cannot run it and every case below "
        "silently stops being tested")


def test_every_clock_case(clock_output):
    oks, failed = _results(clock_output)
    assert not failed, "\n".join(failed)
    assert len(oks) == CLOCK_HARNESS.count('check("'), f"{len(oks)} cases ran: the harness was cut short"
    for case in ("book_ten_total", "nan", "int_min", "elapsed_plus_remaining_is_the_page_total",
                 "both_labels_change_on_the_same_tick"):
        assert case in oks, case


# ── 2. The offline-progress keepsake ─────────────────────────────────────────

ENDED_STUBS = r"""
import Foundation

/// The one `UserDefaults` call set EndedLearnProgress uses, in memory. Every value goes through a
/// property list, as the real store does: a value it cannot hold (a Set) traps here as it is dropped
/// there.
final class TestDefaults {
    static let shared = TestDefaults()
    private var data: [String: Data] = [:]
    func dictionary(forKey key: String) -> [String: Any]? {
        guard let raw = data[key] else { return nil }
        return (try? PropertyListSerialization.propertyList(from: raw, options: [], format: nil)) as? [String: Any]
    }
    func set(_ value: Any?, forKey key: String) {
        guard let value else { data[key] = nil; return }
        data[key] = try! PropertyListSerialization.data(fromPropertyList: value, format: .binary, options: 0)
    }
    func removeObject(forKey key: String) { data[key] = nil }
    func has(_ key: String) -> Bool { data[key] != nil }
    func put(_ value: Any, forKey key: String) { set(value, forKey: key) }
}

@MainActor final class JourneyProgressStore {
    static let shared = JourneyProgressStore()
    var completedTitles: Set<String> = []
    var given: [Set<String>] = []
    func restoreCompleted(_ titles: Set<String>) { given.append(titles) }
}

@MainActor final class BookProgressStore {
    static let shared = BookProgressStore()
    var completed: Set<String> = []
    var given: [Set<String>] = []
    func restoreCompleted(_ keys: Set<String>) { given.append(keys) }
}
"""

ENDED_HARNESS = _CHECK + r"""
typealias E = EndedLearnProgress
let J = MainActor.assumeIsolated { JourneyProgressStore.shared }
let B = MainActor.assumeIsolated { BookProgressStore.shared }
let D = TestDefaults.shared
let mapKey = "learn.endedSessionProgressByUser", legacyKey = "learn.endedSessionProgress"

@MainActor func session(_ user: String?, lessons: Set<String>, cores: Set<String>) {
    J.completedTitles = lessons; B.completed = cores
    E.keep(for: user)
}
@MainActor func given(_ user: String) -> (Set<String>, Set<String>) {
    J.given = []; B.given = []
    E.restore(for: user)
    return (J.given.reduce(into: Set<String>()) { $0.formUnion($1) },
            B.given.reduce(into: Set<String>()) { $0.formUnion($1) })
}
@MainActor func reset() {
    D.removeObject(forKey: mapKey); D.removeObject(forKey: legacyKey)
}

MainActor.assumeIsolated {
    // The bug: B's sign-out on the same phone overwrote A's never-uploaded work.
    reset()
    session("A", lessons: ["Compound Interest"], cores: ["1-2"])
    session("B", lessons: ["Mr. Market"], cores: ["3-1"])
    check("b_gets_only_bs", given("B").0, ["Mr. Market"])
    check("a_keeps_its_own_after_b", given("A").1, ["1-2"])
    check("given_once", given("A").1, [])

    // The bug: B's DELETION erased A's.
    reset()
    session("A", lessons: [], cores: ["2-4"])
    session("B", lessons: [], cores: ["5-5"])
    E.drop(for: "B")
    check("deletion_drops_only_its_own", given("B").1, [])
    check("another_accounts_survive_a_deletion", given("A").1, ["2-4"])
    E.drop(for: nil); E.drop(for: ""); E.drop(for: "never-kept")
    check("dropping_nobody_writes_nothing", D.has(mapKey), false)

    // Nobody, or nothing finished: nothing kept, and an earlier entry is not erased.
    reset()
    session(nil, lessons: ["x"], cores: [])
    session("", lessons: ["x"], cores: [])
    check("no_owner_no_entry", D.has(mapKey), false)
    session("A", lessons: ["First"], cores: [])
    session("A", lessons: [], cores: [])
    check("an_empty_second_end_keeps_the_first", given("A").0, ["First"])

    // The same account twice: unioned, never replaced (completions only grow).
    reset()
    session("A", lessons: ["One"], cores: ["1-1"])
    session("A", lessons: ["Two"], cores: [])
    let both = given("A")
    check("same_account_unions_lessons", both.0, ["One", "Two"])
    check("same_account_unions_cores", both.1, ["1-1"])

    // At most `maxAccounts` (4): the session that ended longest ago goes first.
    reset()
    for user in ["U1", "U2", "U3", "U4", "U5"] { session(user, lessons: [], cores: [user]) }
    check("oldest_past_the_cap_dropped", given("U1").1, [])
    check("newest_kept", given("U5").1, ["U5"])
    check("cap_is_four", E.maxAccounts, 4)
    check("the_rest_kept", [given("U2").1, given("U3").1, given("U4").1], [["U2"], ["U3"], ["U4"]])

    // The single slot an older build wrote is folded into the map and then removed.
    reset()
    D.put(["user": "L", "lessons": ["Old lesson"], "cores": ["9-1"]] as [String: Any], forKey: legacyKey)
    session("M", lessons: ["New"], cores: [])
    check("legacy_slot_removed_on_the_next_write", D.has(legacyKey), false)
    check("legacy_owner_gets_it_back", given("L").1, ["9-1"])
    check("legacy_does_not_leak_to_another", given("M").1, [])
    reset()
    D.put(["user": "L", "lessons": ["Old"], "cores": [String]()] as [String: Any], forKey: legacyKey)
    session("L", lessons: ["Newer"], cores: [])
    check("legacy_and_new_union", given("L").0, ["Old", "Newer"])

    // One malformed row never costs the others.
    reset()
    D.put([
        "": ["lessons": ["ghost"]],
        "bad": "not a row",
        "typed": ["lessons": 7, "cores": ["4-4"], "at": "x"] as [String: Any],
        "good": ["lessons": ["Kept"], "cores": [String](), "at": 1.0] as [String: Any],
    ] as [String: Any], forKey: mapKey)
    check("good_row_survives_bad_ones", given("good").0, ["Kept"])
    let typed = given("typed")
    check("a_wrong_typed_field_reads_empty", typed.0, [])
    check("the_rows_good_field_is_kept", typed.1, ["4-4"])
    check("an_empty_owner_is_nobody", given("").0, [])
    reset()
}
print("DONE|\(failures)")
"""


def _ended_source() -> str:
    src = ENDED.read_text()
    n = src.count("UserDefaults.standard")
    assert n == 2, f"EndedLearnProgress reads UserDefaults.standard {n} times: re-point the stand-in"
    src = src.replace("UserDefaults.standard", "TestDefaults.shared")
    return ENDED_STUBS + "\n" + re.sub(r"(?m)^import Foundation\n", "", src) + "\n" + ENDED_HARNESS


@pytest.fixture(scope="module")
def ended_output() -> str:
    return _run(_ended_source())


def test_every_keepsake_case(ended_output):
    oks, failed = _results(ended_output)
    assert not failed, "\n".join(failed)
    assert len(oks) == ENDED_HARNESS.count('check("'), f"{len(oks)} cases ran: the harness was cut short"
    for case in ("a_keeps_its_own_after_b", "another_accounts_survive_a_deletion", "oldest_past_the_cap_dropped",
                 "legacy_owner_gets_it_back", "good_row_survives_bad_ones"):
        assert case in oks, case
