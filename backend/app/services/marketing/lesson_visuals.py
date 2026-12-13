"""The Myth vs Fact lesson's viral-style visuals (owner decisions 2026-12-12) — pure, FMP-free, no I/O.

Owner, 2026-12-12: "Two-lane animated" (video), "Split MYTH vs FACT panel" (picture), "Yes, add comment question",
then mocks round 7 approved ("Approve, build it"), and for the build: "Scene sheet per lesson (Recommended)" and
"Yes, reuse the cards (Recommended)".

Two blocks, each frozen into the accepted LESSON output at write time (`script_service._frozen_output`) and sent to a
worker that declared WORKER_CAPABILITY_LESSON_V2 (`script_service.worker_script`); the worker draws EXACTLY the block's
strings plus this module's code-owned constants, and the server allows exactly those (`run_service`):

* LESSON_PICTURE_KEY — the split picture (`split_picture_block`): the MYTH said by the red-scarf figure in a speech
  bubble (the myth card's body, or the image title without its "Myth:" label, in curly quotes), then "THE FACT — what
  really worked" over the next two video cards (title + body, VERBATIM — the writer's text, already through compliance
  and the judge), and the lesson's education footer. No writer, prompt or judge change.
* LESSON_ANIM_KEY — the two-lane animated video (`scene_block`): a REVIEWED, code-owned scene per Learn item
  (SCENES, keyed `<kind>:<slug>` as content_pool keys items). Every word on screen in the scene is written here and
  approved by the owner — never by the model. A lesson with no entry gets today's video. A scene's shape is one the
  worker can draw (SCENE_SHAPES, mirrored by `marketing/anim_lesson.py`, pinned equal by tests).

Never add a scene without the owner's approval of its mock; the other three story shapes (flow, shock, missed turn)
need their own approved mocks before any code.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: The template these visuals belong to (selection.TEMPLATES' "myth_vs_fact"); any other lesson keeps today's.
MYTH_TEMPLATE_ID = "myth_vs_fact"

#: Output keys (frozen at write time; never copied from a package).
LESSON_PICTURE_KEY = "lesson_picture"
LESSON_ANIM_KEY = "lesson_anim"
BLOCK_VERSION = 1

# ── the split picture ────────────────────────────────────────────────────────────────────────────────────────────

#: Code-owned strings the split picture draws (mirrored by marketing/anim_lesson.py, pinned equal).
PICTURE_MYTH_TAG = "MYTH"
PICTURE_HEAD_THE = "THE"
PICTURE_HEAD_FACT = "FACT"
PICTURE_HEAD_NOTE = "— what really worked"
#: The lesson picture's education footer (owner 2026-12-12: "should we add like educational purpose - not investment
#: advice?"). Drawn ONLY on the split picture, which must draw it; today's picture keeps post_copy.IMAGE_FOOTER_HEAD.
LESSON_EDU_FOOTER = "For education only · Not investment advice"
PICTURE_CONSTANTS: Tuple[str, ...] = (PICTURE_MYTH_TAG, PICTURE_HEAD_THE, PICTURE_HEAD_FACT, PICTURE_HEAD_NOTE,
                                      LESSON_EDU_FOOTER)
#: Fact cards on the picture: the video cards after the myth card (owner: "Yes, reuse the cards").
#: 2026-12-12 (owner: "why the Fact have only 2 now? i saw we have 3 points?"): every video card that is NOT the myth
#: card is a fact — three when the first card is a fact too (most real myth scripts), two when it labels the myth.
PICTURE_FACTS_MIN, PICTURE_FACTS_MAX = 2, 3
#: Bounds the worker's layout is sized for (the writer's own caps are inside them: card title ≤ 8 words, body ≤ 28).
PICTURE_MYTH_MAX_CHARS = 200
PICTURE_FACT_TITLE_MAX_CHARS = 70
PICTURE_FACT_BODY_MAX_CHARS = 220
_OPEN_Q, _CLOSE_Q = "“", "”"

#: A card title that labels its body as the myth (writer_service._MYTH_TITLE_RE's shape, kept local: this module is
#: imported by the run service and must not pull the writer in).
_MYTH_CARD_TITLE = re.compile(
    r"^\s*(?:the\s+|a\s+)?(?:(?:common|popular|big|biggest|classic|old)\s+)?(?:myth|misconception)"
    r"(?:\s*(?:#|no\.?|number)?\s*(?:[0-9]+|one|two|three))?\s*[:.!?]?\s*$", re.IGNORECASE)
#: An image title that opens with the myth label: "Myth: …" / "MYTH - …".
_MYTH_PREFIX = re.compile(r"^\s*myth\s*[:—–-]\s*", re.IGNORECASE)


def _text(v: Any) -> Optional[str]:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _quoted(s: str) -> str:
    s = s.strip().strip("\"'“”‘’").strip()
    return f"{_OPEN_Q}{s}{_CLOSE_Q}"


def myth_claim(output: Mapping[str, Any]) -> Optional[str]:
    """The myth as the bubble says it (in curly quotes), or None when the output does not label one: the FIRST video
    card's body when its title labels it the myth ("The myth", "Myth #1"), else the image title without its "Myth:"
    label. Never a guess: an unlabelled lesson keeps today's picture."""
    cards = output.get("cards")
    if _first_card_is_myth(cards):
        return _quoted(cards[0]["body"])
    image = output.get("image_post")
    title = _text(image.get("title")) if isinstance(image, dict) else None
    if title and _MYTH_PREFIX.match(title):
        rest = _MYTH_PREFIX.sub("", title, count=1).strip()
        if rest:
            return _quoted(rest)
    return None


def _first_card_is_myth(cards: Any) -> bool:
    if not (isinstance(cards, list) and cards and isinstance(cards[0], dict)):
        return False
    title, body = _text(cards[0].get("title")), _text(cards[0].get("body"))
    return bool(title and body and _MYTH_CARD_TITLE.match(title))


def split_picture_block(output: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The split picture's block for an accepted MYTH lesson output, or None (today's picture): {"v", "myth",
    "facts": [{"title", "body"} ×2-3]} — the myth (`myth_claim`) and every video card that is not the myth card,
    verbatim, in order (all three when the first card is a fact; the two after it when it labels the myth)."""
    if output.get("template_id") != MYTH_TEMPLATE_ID:
        return None
    myth = myth_claim(output)
    cards = output.get("cards")
    if myth is None or not isinstance(cards, list):
        return None
    fact_cards = cards[1:] if _first_card_is_myth(cards) else cards
    if not PICTURE_FACTS_MIN <= len(fact_cards) <= PICTURE_FACTS_MAX:
        return None
    facts: List[Dict[str, str]] = []
    for card in fact_cards:
        if not isinstance(card, dict) or not _text(card.get("title")) or not _text(card.get("body")):
            return None
        facts.append({"title": card["title"], "body": card["body"]})
    block = {"v": BLOCK_VERSION, "myth": myth, "facts": facts}
    return block if split_picture_problem(block) is None else None


def split_picture_problem(block: Any) -> Optional[str]:
    """Why `block` is not a split-picture block this web composes, or None."""
    if not isinstance(block, dict) or set(block) != {"v", "myth", "facts"}:
        return "not a {v, myth, facts} object"
    if block["v"] != BLOCK_VERSION:
        return f"version {block['v']!r}"
    myth = block["myth"]
    if not isinstance(myth, str) or not myth.startswith(_OPEN_Q) or not myth.endswith(_CLOSE_Q) or len(myth) < 4:
        return "myth is not a quoted string"
    if len(myth) > PICTURE_MYTH_MAX_CHARS:
        return f"myth is {len(myth)} characters"
    facts = block["facts"]
    if not isinstance(facts, list) or not PICTURE_FACTS_MIN <= len(facts) <= PICTURE_FACTS_MAX:
        return "facts is not a list of two or three"
    for i, f in enumerate(facts):
        if not isinstance(f, dict) or set(f) != {"title", "body"}:
            return f"facts[{i}] is not a {{title, body}} object"
        if not _text(f["title"]) or len(f["title"]) > PICTURE_FACT_TITLE_MAX_CHARS:
            return f"facts[{i}].title is blank or too long"
        if not _text(f["body"]) or len(f["body"]) > PICTURE_FACT_BODY_MAX_CHARS:
            return f"facts[{i}].body is blank or too long"
    return None


def split_picture_strings(block: Mapping[str, Any]) -> Tuple[str, ...]:
    """Every string the split picture may draw (besides the brand row): the block's and the code-owned constants."""
    out: List[str] = [block["myth"]]
    for f in block["facts"]:
        out += [f["title"], f["body"]]
    return tuple(dict.fromkeys([*out, *PICTURE_CONSTANTS]))


# ── the animated video: the reviewed scene sheet ─────────────────────────────────────────────────────────────────

#: The story shapes the worker draws (marketing/anim_lesson.SHAPES mirrors it). "race" = shape 4 (race / copycats),
#: "piles" = shape 1 (diverging piles). Flow, shock and missed turn need approved mocks first.
SHAPE_RACE, SHAPE_PILES = "race", "piles"
SCENE_SHAPES: Tuple[str, ...] = (SHAPE_RACE, SHAPE_PILES)
#: Code-owned strings every animated lesson may draw (the lane tags, the comment question, the shapes' marks).
ANIM_TAG_MYTH, ANIM_TAG_FACT = "MYTH", "FACT"
ANIM_QUESTION: Tuple[str, str] = ("Did you believe", "the myth?")
ANIM_COMMENT: Tuple[str, ...] = ("Comment", "MYTH", "or", "FACT")
#: Marks a shape draws as glyphs: race the "=" and "?" of the copycats; piles the sack's "$" and "PUT IN".
SHAPE_MARKS: Dict[str, Tuple[str, ...]] = {SHAPE_RACE: ("=", "?"), SHAPE_PILES: ("$", "PUT IN")}
ANIM_CONSTANTS: Tuple[str, ...] = (ANIM_TAG_MYTH, ANIM_TAG_FACT, *ANIM_QUESTION, *ANIM_COMMENT)
#: Bounds the worker's layout is sized for.
STAMP_MAX_CHARS, LABEL_MAX_CHARS, MORAL_LINE_MAX_CHARS = 10, 26, 20
MORAL_LINES_MIN, MORAL_LINES_MAX = 2, 5

#: The reviewed scene sheet. Each entry was approved by the owner as a mock (style_mocks_r7, 2026-12-12).
SCENES: Dict[str, Dict[str, Any]] = {
    "money_moves:tesla-vs-traditional-auto": {
        "shape": SHAPE_RACE,
        "stamps": ["YEAR 1", "YEAR 5", "YEAR 10"],
        "myth_label": "Just a better car",
        "fact_label": "A better business model",
        "moral": ["“A BETTER CAR", "GETS COPIED.", "A BETTER BUSINESS", "MODEL IS HARDER", "TO COPY.”"],
    },
    "journey:compound_interest": {
        "shape": SHAPE_PILES,
        "stamps": ["AGE 25", "AGE 35", "AGE 55"],
        "myth_label": "Wait, then go big",
        "fact_label": "Start small, early",
        "moral": ["“TIME, NOT SIZE,", "DOES THE", "HEAVY LIFTING.”"],
    },
}
_SCENE_FIELDS = ("shape", "stamps", "myth_label", "fact_label", "moral")


def scene_block(output: Mapping[str, Any], content_key: Optional[str]) -> Optional[Dict[str, Any]]:
    """The animated video's block for an accepted MYTH lesson whose Learn item has a reviewed scene, or None (today's
    video): {"v", "key", "shape", "stamps", "myth_label", "fact_label", "moral"} — the sheet's entry, copied."""
    if output.get("template_id") != MYTH_TEMPLATE_ID or not isinstance(content_key, str):
        return None
    scene = SCENES.get(content_key)
    if scene is None:
        return None
    block = {"v": BLOCK_VERSION, "key": content_key, **{k: (list(v) if isinstance(v, list) else v)
                                                        for k, v in scene.items()}}
    return block if scene_problem(block) is None else None


def scene_problem(block: Any) -> Optional[str]:
    """Why `block` is not a scene block of the sheet, or None. A block must equal its sheet entry exactly: the server
    never allows on-screen words the sheet does not hold."""
    if not isinstance(block, dict) or set(block) != {"v", "key", *_SCENE_FIELDS}:
        return "not a scene object"
    if block["v"] != BLOCK_VERSION:
        return f"version {block['v']!r}"
    entry = SCENES.get(block["key"]) if isinstance(block["key"], str) else None
    if entry is None:
        return "no reviewed scene for this lesson"
    if any(block[k] != entry[k] for k in _SCENE_FIELDS):
        return "differs from the reviewed scene"
    return _entry_problem(entry)


def _entry_problem(entry: Mapping[str, Any]) -> Optional[str]:
    if entry.get("shape") not in SCENE_SHAPES:
        return f"shape {entry.get('shape')!r}"
    stamps = entry.get("stamps")
    if not isinstance(stamps, list) or len(stamps) != 3 or not all(
            isinstance(s, str) and s.strip() and len(s) <= STAMP_MAX_CHARS for s in stamps):
        return "stamps"
    for k in ("myth_label", "fact_label"):
        v = entry.get(k)
        if not isinstance(v, str) or not v.strip() or len(v) > LABEL_MAX_CHARS:
            return k
    moral = entry.get("moral")
    if not isinstance(moral, list) or not MORAL_LINES_MIN <= len(moral) <= MORAL_LINES_MAX or not all(
            isinstance(s, str) and s.strip() and len(s) <= MORAL_LINE_MAX_CHARS for s in moral):
        return "moral"
    return None


def scene_strings(block: Mapping[str, Any]) -> Tuple[str, ...]:
    """Every string the animated lesson may draw for `block` (besides the disclaimer card and the burned narration):
    the stamps, the lane labels (as drawn: UPPERCASE), the moral lines and the code-owned constants + shape marks."""
    out = [*block["stamps"], block["myth_label"].upper(), block["fact_label"].upper(), *block["moral"],
           *ANIM_CONSTANTS, *SHAPE_MARKS.get(block["shape"], ())]
    return tuple(dict.fromkeys(out))
