"""The iOS weekly-digest decoder replays 31 server answers, EXECUTED (2026-12-10; two-part 2026-12-12).

The digest card (`frontend/ios/ios/Models/PortfolioDigestModels.swift`) must never fail a decode
on a malformed or newer answer: a failed decode is a blank card with no log. This file pipes the
WHOLE models file, plus the ViewModel's pure `static func display(for:appConsentVersion:hasCurrentConsent:)` cut
out of `PortfolioDigestViewModel.swift`, into `xcrun swift -` with a harness that decodes every
vector in `tests/data/portfolio_digest_decode_vectors_v1.json` and prints one JSON line per case:
the decoded status, the card state, the visible sections, every mover row's `changePct` and
`renderedSign`, every Snapshot row's decoded `trend`, each visible section's drawn AI label
(`shownAILabel`, 2026-12-12 review), the layout's groups (2026-12-18: what moved, what did not,
what has nothing to compare; the old and new level; the footer and the week), the "Recent changes"
part of the Snapshots card built from the same answer (`PortfolioRatingChanges`), each section's note
(without the two grey lines the owner retired on 2026-12-18, which the live server sent until its
deploy), and the lenient fields. Python compares each line with the structured `_WANT`
table below.

Pinned decisions:
  * a NON-EMPTY status this build does not know HIDES the card (backend contract
    `schemas/portfolio_digest.py`; a Retry would fetch the same value again) — main-session
    decision 2026-12-10; a missing status reads `.unavailable` (Retry);
  * a mover's colour is `rendered_sign(change_pct)`: +6.3 → +1, 0.04 ("0.0%") → 0, −0.05 → −1;
  * a bad row is dropped, never the section; a wrong-typed field is nil, never the response;
  * a Snapshot row's `trend` is up / down / same (case-insensitive); null, an unknown word or a
    wrong type is nil (no colour), never a dropped row;
  * an outdated FIRST-format body (concentration / events / quality) draws only its movers.

⚠️ The EXECUTED tests compile Swift: on the owner's Mac they need a build slot (CLAUDE.md
"Machine safety"). Each has "executed" in its name, so a subagent runs `-k "not executed"`,
which still runs the Swift-free self-tests. Skips when xcrun is missing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.services import portfolio_digest_facts as facts_mod

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend/ios/ios"
_MODELS = _IOS / "Models/PortfolioDigestModels.swift"
_VM = _IOS / "ViewModels/PortfolioDigestViewModel.swift"
_VECTORS = Path(__file__).resolve().parent / "data/portfolio_digest_decode_vectors_v1.json"

_DISPLAY_OPENER = "static func display(for response: PortfolioDigestResponseDTO,"

_UNREAD_NOTE = "Not known yet: a rating was still loading or could not be read just now. Try again later."

# name → what the decoded answer must say. `rows` = (ticker, changePct, renderedSign) of the
# FIRST visible section's drawn rows. `display` = this build (consent v5) with the consent given;
# `display_no_consent` = this build before the user gave v5; `display_v3` = a build whose consent
# text (v3) is older than the server asks. Saturday schedule (2026-12-13): there is no button, so
# a degraded answer reads as "arrives Saturday", never "limit reached"; a capped one reads as the
# neutral "No summary for this portfolio this week." (`noSummaryThisWeek`) — a portfolio past the
# Saturday job's per-account number is capped every week, so it is promised nothing.
_WANT: Dict[str, Dict[str, Any]] = {
    "ready_full": {
        "status": "ready", "display": "ready", "visible": ["movers", "snapshots"],
        "rows": [["NVDA", 6.3, 1], ["MSFT", 0.04, 0], ["AAPL", -0.05, -1]],
        "trends": ["up", "down", "same", None, None, None],
        "holdings_count": 6, "generated_at": "2026-12-12T20:00:07+00:00", "digest": True,
        "ai_labels": ["Insight", "Insight"],
        "subtitles": [None, "Since the week of Nov 16"],
        # (name, old level, new level, marks filled): those that rose, then those that fell.
        "changed": [["Profitability", "Soft", "Moderate", 3], ["Growth", "Solid", "Soft", 2]],
        "unchanged": [["Price", "Soft"]],
        "uncompared": ["Financial Health", "Insiders & Ownership", "Extra"], "shared_detail": None,
        "listed": ["Financial Health", "Insiders & Ownership", "Extra"], "unmoved": "No change: Price",
        # An older week compared with is named instead of the covered week.
        "changes": {"period": "Since the week of Nov 16", "stale": None, "note": "Weighted by value."},
        "footer": "6 holdings · Updated every Saturday", "week_line": "Nov 30 – Dec 4",
        # Top Movers (2026-12-13): the section's Insight is Cay AI's summary, drawn as sent.
        "texts": ["Chip stocks rose on data-center demand while the wider technology group was mixed.",
                  "The Profitability rating moved up from Soft to Moderate."],
        "details": ["Rose as demand for data-center chips stayed strong.", None,
                    "Technology stocks also fell this week."],
    },
    "first_format_sections": {
        "status": "outdated", "display": "outdated", "visible": ["movers"],
        "stale_reason": "format_changed", "trends": None, "changes": None,
    },
    "unknown_status": {
        "status": "unavailable", "raw_status": "brand_new_status", "display": "hidden",
        "digest": True,
    },
    "missing_status": {
        "status": "unavailable", "raw_status": None, "display": "unavailable", "digest": True,
    },
    "unknown_section_key": {"status": "ready", "display": "ready", "visible": ["movers", "snapshots"]},
    "row_missing_value": {
        "status": "ready", "display": "ready",
        "rows": [["NVDA", 6.3, 1], ["MSFT", 0.04, 0], ["AAPL", -0.05, -1]],
        # An older body with no `ai_label`: its AI text keeps the "Insight" label.
        "ai_labels": [None, "Insight"],
    },
    "null_change_pct": {"status": "ready", "first_row": ["NVDA", None, 0]},
    "string_change_pct": {"status": "ready", "first_row": ["NVDA", None, 0]},
    # A null / empty label: the movers (no text) carry none; the AI text keeps its label.
    "fractional_generated_at": {"status": "ready", "footer": "6 holdings · Updated every Saturday",
                                "ai_labels": [None, "Insight"]},
    # A wrong-typed label decodes to nil, never a thrown decode.
    "bad_holdings_count": {"status": "ready", "display": "ready", "holdings_count": None,
                           "subtitles": [None, None], "footer": "Updated every Saturday",
                           "ai_labels": [None, "Insight"]},
    "digest_wrong_type": {"status": "ready", "digest": False, "display": "unavailable"},
    "disabled": {"status": "disabled", "display": "hidden"},
    "consent_required": {
        "status": "consent_required", "display": "consentRequired(canGrantHere: true)",
        "display_v3": "consentRequired(canGrantHere: false)", "min_consent_version": 4,
    },
    "outdated_unknown_reason": {"status": "outdated", "display": "outdated", "stale_reason": None},
    "none": {"status": "none", "display": "notGenerated",
             "display_no_consent": "consentRequired(canGrantHere: true)", "digest": False},
    "capped": {"status": "capped", "display": "noSummaryThisWeek", "display_no_consent": "noSummaryThisWeek"},
    "degraded": {"status": "degraded", "display": "notGenerated", "display_no_consent": "notGenerated"},
    # Last week's summary: shown as is with the consent; without v5, the card asks for it first
    # (the app then writes this week's on the user's Allow).
    "outdated_new_week": {"status": "outdated", "display": "outdated", "stale_reason": "new_week",
                          "display_no_consent": "consentRequired(canGrantHere: true)"},
    "nothing_to_compare": {"status": "ready", "display": "ready", "subtitles": [None], "ai_labels": [None],
                           "changed": [], "unchanged": [], "uncompared": ["Profitability", "Growth", "Price"],
                           "shared_detail": "No earlier rating to compare",
                           "listed": [], "unmoved": "No earlier rating to compare",
                           "changes": {"period": "Nov 30 – Dec 4", "stale": None, "note": None},
                           "footer": "1 holding · Updated every Saturday"},
    # The quiet line never repeats the Insight, and bare levels are never listed (2026-12-18).
    "ratings_all_the_same": {"status": "ready", "changed": [], "listed": [], "unmoved": None,
                             "texts": ["Every Snapshot point is at the same level as in the last summary."]},
    "ratings_all_the_same_without_text": {"status": "ready", "changed": [], "listed": [],
                                          "unmoved": "No rating changed level."},
    "ratings_one_lost": {"status": "ready", "listed": ["Growth", "Price"],
                         "unmoved": "No change: Profitability",
                         "changes": {"period": "Nov 30 – Dec 4", "stale": None,
                                     "note": "Not known yet: a rating was still loading."}},
    "ratings_bare_levels_only": {"status": "ready", "listed": [],
                                 "unmoved": "No earlier ratings to compare yet."},
    "ratings_unread_that_week": {
        "status": "outdated", "stale_reason": "holdings_changed", "listed": [], "unmoved": None,
        "changes": {"period": "Nov 30 – Dec 4", "stale": "Written before your latest holdings change.",
                    "note": "The rating changes couldn't be worked out for this week."}},
    "ratings_none": {"status": "ready", "changes": None, "listed": [], "unmoved": None},
    # The two grey lines of a server from before 2026-12-18 (owner: "remove it for me").
    "old_server_lines": {"status": "ready", "notes": [None, None], "subtitles": [None, None],
                         "changes": {"period": "Nov 30 – Dec 4", "stale": None, "note": None}},
    "old_server_lines_with_more": {
        "status": "outdated",
        "notes": ["Not known (could not be read just now): PLUG. No weekly figure: SOLUSD.", _UNREAD_NOTE],
        "subtitles": [None, "Since the week of Nov 9"],
        "changes": {"period": "Since the week of Nov 9", "note": _UNREAD_NOTE,
                    "stale": "Written before your latest holdings change."}},
    "old_server_lines_no_week": {"status": "ready", "notes": [None, None], "week_line": None,
                                 "changes": {"period": "Since the week of Nov 23", "stale": None, "note": None}},
    "old_server_line_beside_a_subtitle": {"status": "ready", "notes": [None, None],
                                          "subtitles": [None, "Since the week of Nov 2"]},
    "old_server_lines_over_new_year": {"status": "ready", "notes": [None, None],
                                       "changes": {"period": "Jan 4 – Jan 8", "stale": None, "note": None}},
    "notes_that_only_look_alike": {
        "status": "ready", "subtitles": [None, None],
        "notes": ["Change from the opening price.  Moves are read for the 30 largest holdings.",
                  "Compared with the summary for last week."]},
}


def _vectors() -> List[Dict[str, Any]]:
    return json.loads(_VECTORS.read_text(encoding="utf-8"))


def _cut_display(vm_source: str) -> str:
    """The brace-bounded `static func display(for response:…)` of the ViewModel."""
    at = vm_source.index(_DISPLAY_OPENER)
    brace = vm_source.index("{", at)
    depth = 0
    for i in range(brace, len(vm_source)):
        if vm_source[i] == "{":
            depth += 1
        elif vm_source[i] == "}":
            depth -= 1
            if depth == 0:
                return vm_source[at:i + 1]
    raise AssertionError("unbalanced braces after the display opener")


_HARNESS = r'''
enum PortfolioDigestViewModel {
    __DISPLAY__
}

func caseName(_ d: PortfolioDigestDisplay) -> String {
    switch d {
    case .hidden: return "hidden"
    case .loading(let s): return "loading(showsCard: \(s))"
    case .working: return "working"
    case .stillWorking: return "stillWorking"
    case .locked: return "locked"
    case .consentRequired(let g): return "consentRequired(canGrantHere: \(g))"
    case .notGenerated: return "notGenerated"
    case .noSummaryThisWeek: return "noSummaryThisWeek"
    case .ready: return "ready"
    case .outdated: return "outdated"
    case .notEnoughData: return "notEnoughData"
    case .unavailable: return "unavailable"
    }
}

func opt(_ x: Any?) -> Any { x ?? NSNull() }

let raw = #"""
__VECTORS__
"""#
let cases = try! JSONSerialization.jsonObject(with: Data(raw.utf8)) as! [[String: Any]]
for c in cases {
    let name = c["name"] as! String
    let body = try! JSONSerialization.data(withJSONObject: c["json"]!, options: [.fragmentsAllowed])
    var out: [String: Any] = ["name": name]
    do {
        let r = try JSONDecoder().decode(PortfolioDigestResponseDTO.self, from: body)
        out["decoded"] = true
        out["status"] = r.status.rawValue
        out["raw_status"] = opt(r.rawStatus)
        out["display"] = caseName(PortfolioDigestViewModel.display(for: r, appConsentVersion: 5,
                                                                   hasCurrentConsent: true))
        out["display_no_consent"] = caseName(PortfolioDigestViewModel.display(for: r, appConsentVersion: 5,
                                                                              hasCurrentConsent: false))
        out["display_v3"] = caseName(PortfolioDigestViewModel.display(for: r, appConsentVersion: 3,
                                                                      hasCurrentConsent: false))
        out["digest"] = r.digest != nil
        out["stale_reason"] = opt(r.staleReason?.rawValue)
        out["min_consent_version"] = opt(r.minConsentVersion)
        if let d = r.digest {
            out["visible"] = d.visibleSections.map { $0.key }
            out["holdings_count"] = opt(d.holdingsCount)
            out["generated_at"] = opt(d.generatedAt)
            out["subtitles"] = d.visibleSections.map { opt($0.subtitle) }
            out["notes"] = d.visibleSections.map { opt($0.note) }
            out["footer"] = d.footerText
            out["week_line"] = opt(PortfolioDigestCopy.weekLine(r.week))
            if let part = PortfolioRatingChanges(portfolioId: "p", digest: d,
                                                 weekText: PortfolioDigestCopy.weekLine(r.week),
                                                 staleReason: r.staleReason) {
                out["changes"] = ["period": opt(part.periodText), "stale": opt(part.staleNote),
                                  "note": opt(part.note)]
            } else {
                out["changes"] = NSNull()
            }
            let rows = d.visibleSections.first?.shownRows ?? []
            out["rows"] = rows.map { [$0.ticker ?? "", opt($0.changePct), $0.renderedSign] as [Any] }
            out["ai_labels"] = d.visibleSections.map { opt($0.shownAILabel) }
            out["texts"] = d.visibleSections.map { opt($0.shownText) }
            out["details"] = rows.map { opt($0.detail) }
            if let snap = d.visibleSections.first(where: { $0.sectionKey == .snapshots }) {
                out["trends"] = snap.shownRows.map { opt($0.trend?.rawValue) }
                out["changed"] = snap.changedRows.map {
                    [$0.label, opt($0.ratingChange?.before), opt($0.ratingChange?.after),
                     opt($0.ratingChange?.afterStep)] as [Any]
                }
                out["unchanged"] = snap.unchangedRows.map { [$0.label, opt($0.ratingChange?.after)] as [Any] }
                out["uncompared"] = snap.uncomparedRows.map { $0.label }
                out["shared_detail"] = opt(snap.sharedUncomparedDetail)
                out["listed"] = snap.listedUncomparedRows.map { $0.label }
                out["unmoved"] = opt(snap.unmovedText)
            } else {
                out["trends"] = NSNull()
            }
        }
    } catch {
        out["decoded"] = false
        out["error"] = "\(type(of: error)): \(error)"
    }
    let line = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
    print("VEC|" + String(data: line, encoding: .utf8)!)
}
print("DONE|\(cases.count)")
'''


def _harness_source() -> str:
    models = _MODELS.read_text(encoding="utf-8")
    display = _cut_display(_VM.read_text(encoding="utf-8"))
    vectors = json.dumps(_vectors(), ensure_ascii=False)
    assert '"""#' not in vectors
    return models + "\n" + _HARNESS.replace("__DISPLAY__", display).replace("__VECTORS__", vectors)


def _parse(stdout: str) -> Dict[str, Dict[str, Any]]:
    got: Dict[str, Dict[str, Any]] = {}
    done = None
    for line in stdout.splitlines():
        if line.startswith("VEC|"):
            row = json.loads(line[4:])
            got[row["name"]] = row
        elif line.startswith("DONE|"):
            done = int(line[5:])
    assert done == len(_vectors()), f"harness did not finish every case (DONE={done})"
    return got


def _problems(got: Dict[str, Dict[str, Any]]) -> List[str]:
    problems: List[str] = []
    for name, want in _WANT.items():
        row = got.get(name)
        if row is None:
            problems.append(f"{name}: no output line")
            continue
        if row.get("decoded") is not True:
            problems.append(f"{name}: the decode THREW ({row.get('error')}) — a blank card")
            continue
        for key, value in want.items():
            if key == "first_row":
                actual = (row.get("rows") or [None])[0]
            else:
                actual = row.get(key, "<absent>")
            if isinstance(value, list) and isinstance(actual, list):
                if json.dumps(actual) != json.dumps(value):
                    problems.append(f"{name}.{key}: {actual!r} != {value!r}")
            elif actual != value:
                problems.append(f"{name}.{key}: {actual!r} != {value!r}")
    return problems


# ── Swift-free self-tests (any agent may run these) ──────────────────────────────────────


def test_every_vector_has_a_structured_expectation():
    names = [v["name"] for v in _vectors()]
    assert len(names) == len(set(names)) == 31
    assert set(names) == set(_WANT), sorted(set(names) ^ set(_WANT))


def test_the_display_mapping_is_cut_whole_and_self_contained():
    display = _cut_display(_VM.read_text(encoding="utf-8"))
    assert display.rstrip().endswith("}") and "switch response.status" in display
    for banned in ("self.", "phase", "portfolioStore", "apiClient", "AIConsentStore"):
        assert banned not in display, f"the pure mapping now reads {banned!r}: the harness cannot cut it"


def test_the_models_file_is_foundation_only():
    imports = [ln.strip() for ln in _MODELS.read_text(encoding="utf-8").splitlines()
               if ln.startswith("import ")]
    assert imports == ["import Foundation", "import OSLog"], imports


def test_the_server_drops_the_same_lines_from_the_same_answers():
    """The app drops the two retired grey lines by the server's own rule: for every answer above
    that pins a note, the server's clean-up gives exactly what the app is expected to show."""
    checked = 0
    for vector in _vectors():
        want = _WANT[vector["name"]]
        if "notes" not in want:
            continue
        answer = vector["json"]
        week = date.fromisoformat(answer["week"]["start_date"]) if answer["week"] else None
        movers, ratings = answer["digest"]["sections"]
        subtitle, note = facts_mod.current_snapshot_compare(ratings["subtitle"], ratings["note"], week)
        if ratings["subtitle"] is None:      # beside a subtitle the server leaves the note alone
            assert [facts_mod.current_movers_note(movers["note"]), note] == want["notes"], vector["name"]
        if "subtitles" in want:
            assert subtitle == want["subtitles"][1], vector["name"]
        checked += 1
    assert checked == 6


def test_the_comparator_flags_a_wrong_card_state_and_a_wrong_sign():
    good = {n: {"decoded": True, **w} for n, w in _WANT.items()}
    good["consent_required"]["display_v3"] = _WANT["consent_required"]["display_v3"]
    for name in ("null_change_pct", "string_change_pct"):
        good[name]["rows"] = [_WANT[name]["first_row"]]
    assert _problems(good) == []
    bad = json.loads(json.dumps(good))
    bad["unknown_status"]["display"] = "unavailable"
    bad["ready_full"]["rows"][1][2] = 1
    bad["missing_status"]["decoded"] = False
    bad["ready_full"]["trends"][4] = "same"          # an unknown word must read nil
    found = _problems(bad)
    assert any(p.startswith("ready_full.trends") for p in found)
    assert any(p.startswith("unknown_status.display") for p in found)
    assert any(p.startswith("ready_full.rows") for p in found)
    assert any(p.startswith("missing_status: the decode THREW") for p in found)


# ── executed (needs a build slot) ─────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def swift_output() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=_harness_source(), text=True, encoding="utf-8",
            capture_output=True, timeout=300, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    assert proc.returncode == 0, f"swift failed:\nSTDOUT:\n{proc.stdout[-4000:]}\nSTDERR:\n{proc.stderr[-6000:]}"
    return proc.stdout


def test_digest_decode_executed_every_vector_matches(swift_output: str):
    assert _problems(_parse(swift_output)) == []


def test_digest_decode_executed_no_case_throws(swift_output: str):
    got = _parse(swift_output)
    assert all(row.get("decoded") is True for row in got.values()), [
        (n, r.get("error")) for n, r in got.items() if r.get("decoded") is not True
    ]
