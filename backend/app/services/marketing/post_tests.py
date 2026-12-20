"""Follower-growth tests: which arm of a comparison a published video belongs to, and the plain verdict (pure).

One test runs at a time, named by MARKETING_POST_TEST ("" = none: no post row changes). `create_posts` stamps
`metadata[POST_METADATA_TEST] = {"id", "arm"}` on the run's VIDEO posts; the weekly digest compares the arms.

The arm is what the accepted script WAS (`output["video_style"]`, absent = today's video), never what a calendar said
it should be: a new-style video that fell back to today's video is counted as today's. An unknown test id or an unknown
style stamps nothing (logged) — a wrong label would decide the test wrongly, a missing one only makes it longer.
"""
from __future__ import annotations

import logging
import statistics
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

logger = logging.getLogger(__name__)

#: The accepted output's key naming the video style it was written for. Absent (every script today) = STYLE_TODAY.
VIDEO_STYLE_KEY = "video_style"
STYLE_TODAY = "today"
STYLE_CLAIM = "claim_first"


class PostTest(NamedTuple):
    """One comparison on one platform: `arms` = {video style: the owner's words}, the control first."""
    id: str
    name: str
    platform: str
    arms: Tuple[Tuple[str, str], ...]
    per_arm: int          # measured videos each arm needs before any verdict
    min_gain: float       # percentage points of 3-second hold the new arm must add


#: `per_arm` / `min_gain`: TikTok's 3-second hold varies by ~9.6 points from post to post (measured 2026-12-19 over the
#: channel's own videos), so 12 videos an arm can show a 10-point change and nothing smaller.
TESTS: Dict[str, PostTest] = {
    "opening_1": PostTest("opening_1", "surprise-first videos against today's", "tiktok",
                          ((STYLE_TODAY, "today's video"), (STYLE_CLAIM, "surprise-first video")), 12, 10.0),
}


def arm_note(output: Any, test_id: Any) -> Optional[Dict[str, str]]:
    """The note for this run's video posts, or None (no test on, an unknown id, a style the test does not hold)."""
    if not isinstance(test_id, str) or not test_id.strip():
        return None
    test = TESTS.get(test_id.strip())
    if test is None:
        logger.error("marketing: MARKETING_POST_TEST=%r is not a known test (%s) — no post is labelled",
                     test_id[:40], ", ".join(sorted(TESTS)))
        return None
    style = output.get(VIDEO_STYLE_KEY) if isinstance(output, Mapping) else None
    arm = STYLE_TODAY if style is None else style
    if not isinstance(arm, str) or arm not in dict(test.arms):
        logger.warning("marketing: the accepted output's %s=%r is in no arm of test %s — its posts are not labelled",
                       VIDEO_STYLE_KEY, str(style)[:40], test.id)
        return None
    return {"id": test.id, "arm": arm}


def read_note(note: Any) -> Optional[Tuple[str, str]]:
    """A STORED note as (test id, arm), or None unless both are known."""
    if not isinstance(note, Mapping):
        return None
    tid, arm = note.get("id"), note.get("arm")
    if not isinstance(tid, str) or not isinstance(arm, str) or tid not in TESTS or arm not in dict(TESTS[tid].arms):
        return None
    return tid, arm


def verdict(test: PostTest, holds: Mapping[str, List[float]]) -> Dict[str, Any]:
    """The comparison of the two arms' 3-second holds (percentages): each arm's count and mean, the gain, and
    `state` = "early" (an arm is below `per_arm`), "better" / "worse" (the means differ by at least `min_gain`) or
    "same". Pure."""
    control, new = test.arms[0][0], test.arms[1][0]
    arms = [(arm, words, list(holds.get(arm) or [])) for arm, words in test.arms]
    means = {arm: statistics.fmean(values) if values else None for arm, _w, values in arms}
    gain = means[new] - means[control] if means[new] is not None and means[control] is not None else None
    if any(len(values) < test.per_arm for _a, _w, values in arms) or gain is None:
        state = "early"
    elif gain >= test.min_gain:
        state = "better"
    elif gain <= -test.min_gain:
        state = "worse"
    else:
        state = "same"
    return {"id": test.id, "name": test.name, "per_arm": test.per_arm, "min_gain": test.min_gain, "state": state,
            "gain": gain, "arms": [{"arm": a, "words": w, "n": len(v), "mean": means[a]} for a, w, v in arms]}
