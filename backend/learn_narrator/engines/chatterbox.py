"""
learn_narrator/engines/chatterbox.py — the catalog voice on CPU: the Chatterbox 0.1.7 clone of
`assets/caydex_voice_achird_v2.wav`, rendered and assembled like `scripts/clone_learn_audio.py`
voiced every Money Moves article (CLONE_MODE=block, approved 2026-06-24). The owner's decision
(2026-10-22) keeps this voice if the Phase-0 benchmark passes.

What is pinned, and why:
  * EXAG / CFG / TARGET_WPM / BLOCK_PAUSE / SENT_PAUSE / SR are AST-pinned equal to
    clone_learn_audio.py (tests/test_learn_narrator_worker.py) — the job also carries the voice it
    froze, and `voice_params` refuses one outside the ranges below.
  * EVERY `generate(` call passes `exaggeration=`: chatterbox/tts.py:208-231 re-builds the emotion
    conditioning whenever the argument differs from the prepared one, and its DEFAULT is 0.5 — so
    leaving it out silently renders at 0.5 after `prepare_conditionals(…, exaggeration=0.65)`.
    An AST test fails on any `generate(` without it; `render` also asserts the prepared
    `conds.t3.emotion_adv` equals the job's exaggeration before the first block.
  * The conditioning is prepared ONCE (`prepare_conditionals(REF, exaggeration=…)`), then each call
    is `generate(text, exaggeration=…, cfg_weight=…)` under `torch.manual_seed(SEED + i)` for block
    i. The script re-prepared it per call (same deterministic result, ~1 s each wasted).

The 40-second cap. Chatterbox stops at 1,000 speech tokens = 40.0 s of raw audio and SILENTLY drops
the rest of the text. One call per block (the catalog's block mode) fits plain prose — the
catalog's longest block, 93 words, fits — but not a block dense with figures: the plan's own
75-word worst case says ~128 words aloud ("$574.8 billion" is eight), ≈ 47 s at a natural pace. So:
  1. `call_groups`: a block whose SPOKEN words would run past SPLIT_ESTIMATE_SECONDS at NATURAL_WPS is
     rendered as consecutive sentence groups, joined by SENT_PAUSE — exactly how the script's
     sentence mode joins sentences. A block that fits is ONE call, as in block mode.
  2. The per-call gate (`block_gate`): ≥ TRUNCATION_SECONDS raw, or outside WPS_BAND spoken words per
     raw second (a skipped clause, a run-on, a stall) → rendered once more with seed +
     RERENDER_SEED_OFFSET. A TRUNCATED call of two or more sentences is re-rendered as two halves
     instead (a new seed cannot make the same text fit). A call whose same-text re-render is STILL
     too fast is then re-rendered as shorter calls (`fast_split`: whole sentences, then clauses of
     one long sentence, ≤ FAST_SPLIT_SECONDS each — a long call speaks fast, and the render is
     seeded, so a new seed alone moved W49's block 23 only from 3.99 to 3.68 w/s), each tried with
     up to two seeds (SPLIT_SEED_OFFSETS). The re-seed comes FIRST: it passes most too-fast calls
     (W49's block 4) and keeps every v2-passed block's calls and audio. Failing again, the job fails with
     `block_gate` naming the block.
Words are SPOKEN words (`timings.spoken_word_count`): counting whitespace tokens would fail an honest
figure-dense block for being slow.

Rendered in PARTS (`render_part`, RENDER_PART_BLOCKS blocks per child process; main.py runs them,
then the assembling `render` child, which loads no model when every block is saved). The first live
render (2026-10-24, 3M, 75 blocks on Railway's 4 vCPU / 8 GB) grew block by block in ONE process and
was SIGKILLed at the memory limit after ~30 blocks. A fresh process per part bounds that growth
whatever its cause. Each finished block is saved at once (`save_block`, under PARTS_DIR) and reused
by any later child of the same job, and every block keeps its own seed (SEED + i), so the audio is
the one a single process would make.

Assembly (`assemble_plan`, as the script): native wpm over the blocks' SPOKEN words
(`timings.spoken_word_count` of each block's text, `plan_words`) and raw speech samples → atempo =
TARGET_WPM / native, clamped to ATEMPO_RANGE (0.80–1.10); pauses (BLOCK_PAUSE between blocks,
SENT_PAUSE inside a split block) inserted BEFORE the tempo pass, so they land at their length after
it; then ffmpeg atempo + AAC 96k, plus `+faststart` so iOS can start playback before the file is in.

Why SPOKEN words (pipeline v2, 2026-11-01). v1 counted whitespace tokens, like the script. The
published W44 Deep Dive has 161 figure tokens ("$57.0B", "12.3%") that the voice says as several
words each, so its native pace LOOKED slow (≈139 tokens/min) and v1 sped the whole file up by 1.188:
the listener heard ~25% too fast (7.3 syllables/s against the catalog's 5.2). Counting what the voice
says, the catalog's measured raw pace is ≈182 spoken words/min (atempo ≈0.91), whatever the figures.
The cap bounds any future miscount: a speed-up past 1.10 is audibly rushed, and the result instead
lands slower than TARGET_WPM, where the file's pace band (verify.py) fails it loudly. `render` reports
the unclamped `atempo_wanted` and `atempo_clamped` (into the job's `checks.worker.worker`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from learn_narrator import timings as tm

logger = logging.getLogger("learn_narrator.chatterbox")

#: Bump with any change to synthesis, the gate, assembly or encoding (written into the m4a and
#: reported with every job). It is also the saved blocks' key (`load_block`): a block saved under
#: another version is rendered again, never stitched into this one's assembly.
#: v2 (2026-11-01): the tempo plan counts SPOKEN words and atempo is capped at ATEMPO_RANGE.
#: v3 (2026-12-04, live ~20 min): a too-fast call was re-rendered as shorter calls INSTEAD of the
#: same-text re-seed — a regression: W49's block 4 (3.89 w/s first) had passed v2 on that re-seed, and
#: its v3 split part ran 3.63, failing the piece.
#: v4 (2026-12-04): v2's ladder, unchanged (every block v2 passed gets the same calls and audio); only
#: when the same-text re-seed ALSO runs too fast is the call re-rendered as shorter calls
#: (`fast_split`), each with SPLIT_SEED_OFFSETS' seeds.
#: v5 (2026-12-04): a call flagged TOO FAST is re-judged on `paced_word_count` (tens + ones = one word)
#: on a second or later render of the same text (never a first render — of the block, a truncation
#: half or a shorter call: another render is the skip check) — the rebuilt
#: W49 failed block 45, a one-sentence figure line whose re-seed ran an ordinary 5.8 syllables/s; and a
#: call `fast_split` cannot cut gets SPLIT_SEED_OFFSETS' same-text seeds. Within the full count's band
#: and PACED_MAX_WPS; never the short band. Every block v2 passed gets v2's calls and audio.
PIPELINE_VERSION = "chatterbox-0.1.7/block/aac96k/v5"

ASSETS = Path(__file__).resolve().parent.parent / "assets"
REF_NAME = "caydex_voice_achird_v2"
REF = ASSETS / f"{REF_NAME}.wav"
#: sha256 of the reference clip (tests pin it to backend/data/voice_clone/refs/ too).
REF_SHA256 = "7c99bdcefdd6b1e673d10072e78a84293d065a7587869109b4e2a05f220eb1ae"

EXAG = 0.65            # expressiveness / energy (approved)
CFG = 0.40
TARGET_WPM = 165       # 170 (Gemini original) - 3%
SENT_PAUSE = 0.20      # seconds of silence after a sentence (sentence mode only)
BLOCK_PAUSE = 0.60     # seconds at a paragraph / title->paragraph boundary
SR = 24000             # Chatterbox sample rate

SEED = 20261022
RERENDER_SEED_OFFSET = 1000
#: Seed distance between the calls of one split block (keeps them apart from every block's seed).
CALL_SEED_STRIDE = 100_000
#: Chatterbox's hard cap is 1,000 speech tokens = 40.0 s; a call this long was (almost surely) cut.
TRUNCATION_SECONDS = 39.5
#: Spoken words per RAW second (before the tempo pass) — the plan's band. Measured 2026-10-22 on the
#: 23 raw block renders cached on the owner's Mac (data/voice_clone/_block_cache, the catalog's own
#: settings): paragraphs speak 2.6-3.6 spoken words/s (mean ≈ 3.0; one at exactly 3.60).
WPS_BAND: Tuple[float, float] = (1.8, 3.6)
#: A call of fewer spoken words than this is held to SHORT_WPS_BAND instead: Chatterbox pads every
#: call with silence, which a title cannot amortise — the same cache has "Two Identical Engines"
#: (3 words) at 1.96 s = 1.53 w/s and 3-6-word titles at 1.5-3.4 w/s. Under the plan's 1.8 floor
#: every 3-word section title would fail twice and fail the job. The wide band still catches an
#: empty render or a stall (3 words in 4 s).
SHORT_CALL_WORDS = 8
SHORT_WPS_BAND: Tuple[float, float] = (0.9, 5.0)
#: A block estimated longer than this (spoken words ÷ NATURAL_WPS) is split at sentence boundaries:
#: 38 s at the measured mean of 3.0 w/s ≈ 114 spoken words, so every catalog block (the longest says
#: 109 words and was voiced in one call) stays ONE call, while the plan's figure-dense worst case
#: (~128 spoken words) is split. A slower render that still truncates is split reactively (`halves`).
SPLIT_ESTIMATE_SECONDS = 38.0
NATURAL_WPS = 3.0
#: The budget of `fast_split`, the LAST rung (pipeline v4): a call whose same-text re-seed is STILL too
#: fast is re-rendered as shorter calls — never instead of the re-seed (v3 did, and failed W49's block
#: 4, which the re-seed passes). History (2026-12-04, the 350 blocks of the 7 READY jobs + W45/W49):
#: the re-seed passed every too-fast first render but two figure-dense 45-98-word calls (W45, W49's
#: block 23 at 3.99 then 3.68 w/s); among PASSING calls none of ≤ 50 spoken words ran above 3.47 w/s,
#: but a first render of 38-49 words did fail, and a 17-word split part ran 3.63 — so shorter calls
#: raise the odds without guaranteeing a pass; their own pass rate is not measured yet. 12 s ≈ 36
#: spoken words at NATURAL_WPS — W49's block 23 (98 spoken words, 3 sentences) is cut 32 / 31 / 35.
FAST_SPLIT_SECONDS = 12.0
#: The seeds of a `fast_split` re-render: part k of a call seeded S is tried with S + offset +
#: CALL_SEED_STRIDE * k for each offset in turn, stopping at the first that passes. Short calls are
#: cheap, and a short call can run fast too (W49's block 4 split part: 17 words at 3.63 w/s).
SPLIT_SEED_OFFSETS: Tuple[int, ...] = (2 * RERENDER_SEED_OFFSET, 3 * RERENDER_SEED_OFFSET)
#: Number words for `paced_word_count`.
_TENS_WORDS = frozenset(tm._TENS[2:])
_UNIT_WORDS = frozenset(tm._ONES[1:10])
#: The paced count never clears a call above this many FULL-count spoken words/s (v5). The reviews of
#: 2026-12-04: without a bound a date line ("September 27, 2025": 9 words, 7 paced) could pass at 4.6
#: w/s ≈ 8.7 syllables/s. 4.0 keeps W49 block 45's re-seed (3.80) and is ~11% over the prose ceiling.
PACED_MAX_WPS = 4.0


def paced_word_count(text: str) -> int:
    """`timings.spoken_word_count` with every tens + ones pair of one written number counted as ONE
    word ("fifty-two", as English writes it) — the count a too-fast verdict is re-judged on (v5).
    Number words are short: the gate's ceiling (3.6 w/s) was measured on catalog PROSE (≈ 1.83
    syllables a word); figure text runs ≈ 1.5, so an ordinary pace scores high. On the 264 READY
    calls of ≥ 8 spoken words (2026-12-04) words/s rose with the share of figure words (r 0.44) while
    syllables/s barely moved (r 0.20); W49's block 45 ("Net income moved from $52.2 million to $472.3
    million.") re-seeded at 3.80 w/s = 5.8 syllables/s, the 90th percentile of passing calls. Joined,
    it is 17 words (3.40 w/s). Only ever LOWERS a count, and is used only to clear a TOO-FAST flag on a
    SECOND or later render of the same text (never the first render of any text — the block, a
    truncation half or a shorter call: a too-fast first render may have dropped a figure word, so it
    always gets another render) — the floor, the truncation check, the tempo plan and the aligner
    keep the full count."""
    n = 0
    for spoken in tm.spoken_words_per_word(tm.strip_markup(text).split()):
        n += len(spoken) - sum(1 for a, b in zip(spoken, spoken[1:]) if a in _TENS_WORDS and b in _UNIT_WORDS)
    return n


def _verdict(gate: Callable[[int, float], Optional[str]], text: str, spoken: int, seconds: float,
             paced: Optional[Callable[[str], int]]) -> Optional[str]:
    """`gate(spoken, seconds)`, except that a TOO-FAST verdict on a call that is not truncated is
    cleared when `paced(text)` words in `seconds` sit inside the band of the FULL count (v5) — never
    the short-call band a lower count could fall into (an 8-word call stays on 1.8-3.6, not 0.9-5.0) —
    and the full count stays at or under PACED_MAX_WPS. Without `paced` (Kokoro, and every FIRST
    render) it is the gate itself. A call the gate passes is never re-judged, and a too-slow, empty or
    truncated call is never cleared."""
    reason = gate(spoken, seconds)
    if reason is None or paced is None or seconds >= TRUNCATION_SECONDS or not too_fast(spoken, seconds):
        return reason
    if spoken / seconds > PACED_MAX_WPS:
        return reason
    lo, hi = band_for(spoken)
    return None if lo <= max(1, paced(text)) / seconds <= hi else reason


def _judge_rerender(i: int, gate: Callable[[int, float], Optional[str]], text: str, spoken: int, seconds: float,
                    paced: Optional[Callable[[str], int]], seed: int,
                    progress: Callable[[str], None]) -> Optional[str]:
    """`_verdict` for a re-render, saying so when the paced count is what passed it (never silent)."""
    verdict = _verdict(gate, text, spoken, seconds, paced)
    if verdict is None and paced is not None and gate(spoken, seconds) is not None:
        progress(f"block {i}: seed {seed} kept on the paced count ({paced(text)} paced words, "
                 f"{paced(text) / seconds:.2f}/s; {spoken / seconds:.2f} spoken words/s)")
    return verdict
#: A clause piece of fewer spoken words than this joins its neighbour (`_clause_atoms`).
MIN_CLAUSE_WORDS = 4
#: The tempo pass's bounds (pipeline v2; v1 and the script allowed 0.5–2.0). Chosen from the same 23
#: raw catalog block renders WPS_BAND was measured on (MEASURED_CATALOG_CALLS in the worker test): their
#: pooled raw pace is 3.03 spoken words/s = 182 wpm, so a catalog-style render is SLOWED (≈0.91), not
#: sped up.
#:   * 1.10 ceiling: full correction down to a native 150 spoken wpm (2.5 w/s, ~17% under that mean).
#:     W44's 1.188 was a miscount, not a slow voice; anything slower than 2.5 w/s article-wide is a
#:     stall or a miscount, and rushing it (as W44 was) is the failure listeners hear. Capped, the file
#:     lands under TARGET_WPM and verify.py's pace band refuses it (`voice_out_of_band`).
#:   * 0.80 floor: full correction up to a native 206 spoken wpm (3.44 w/s, ~13% over the mean; the
#:     per-call gate stops any single call above 3.6 w/s). A slow-down past 20% audibly smears the voice
#:     (atempo's overlap-add), and a render that fast is more likely skipping words than speaking fast.
ATEMPO_RANGE: Tuple[float, float] = (0.80, 1.10)
ENCODE_TIMEOUT_SECONDS = 600
#: Blocks per `render_part` child (see the module docstring). Measured on Railway 2026-10-24: the
#: loaded model holds ~4.5 GB, then each block adds ~120-170 MB that is never given back (8 GB was
#: reached ~30 blocks in). 10 blocks → a peak near 6.2 GB under the 8 GB limit; each extra child
#: reloads the model (~1-2 min). Each part logs its peak ("peak N MB") to check that margin.
RENDER_PART_BLOCKS = 10
#: Where `save_block` keeps each finished block, under the job's out_dir.
PARTS_DIR = "parts"

#: What a job's frozen voice may ask for. The reference is the one clip baked into the image.
EXAG_RANGE: Tuple[float, float] = (0.25, 2.0)
CFG_RANGE: Tuple[float, float] = (0.0, 1.0)
WPM_RANGE: Tuple[int, int] = (120, 200)


class BlockGateFailed(RuntimeError):
    def __init__(self, i: int, reason: str) -> None:
        super().__init__(f"block {i}: {reason}")
        self.i = i
        self.reason = reason


class VoiceUnsupported(ValueError):
    pass


@dataclass(frozen=True)
class Voice:
    exaggeration: float
    cfg_weight: float
    target_wpm: int


def voice_params(voice: Mapping[str, Any]) -> Voice:
    """The job's frozen voice → render parameters. A missing key takes the catalog value (with a
    WARNING); a value outside its range, or any reference but the baked clip, is VoiceUnsupported."""
    voice = dict(voice or {})
    ref = voice.get("ref", REF_NAME)
    if ref != REF_NAME:
        raise VoiceUnsupported(f"reference {ref!r} is not baked into this image (only {REF_NAME})")

    def num(key: str, default: float, lo: float, hi: float) -> float:
        if key not in voice:
            logger.warning("job voice has no %s — using the catalog's %s", key, default)
            return default
        v = voice[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= float(v) <= hi:
            raise VoiceUnsupported(f"{key}={v!r} is outside {lo}-{hi}")
        return float(v)

    exag = num("exaggeration", EXAG, *EXAG_RANGE)
    cfg = num("cfg_weight", CFG, *CFG_RANGE)
    wpm = num("target_wpm", TARGET_WPM, *WPM_RANGE)
    if exag != EXAG or cfg != CFG or wpm != TARGET_WPM:
        logger.warning("job voice differs from the catalog's (exaggeration %s, cfg %s, %s wpm): "
                       "exaggeration=%s cfg_weight=%s target_wpm=%s", EXAG, CFG, TARGET_WPM, exag, cfg, wpm)
    return Voice(exag, cfg, int(round(wpm)))


# ── pure helpers (unit-tested) ────────────────────────────────────────────────


def band_for(spoken_words: int) -> Tuple[float, float]:
    return SHORT_WPS_BAND if spoken_words < SHORT_CALL_WORDS else WPS_BAND


def pace_problem(spoken_words: int, raw_seconds: float) -> Optional[str]:
    """The words/s half of the gate (shared with Kokoro's)."""
    if raw_seconds <= 0:
        return "no audio"
    wps = spoken_words / raw_seconds
    lo, hi = band_for(spoken_words)
    if not lo <= wps <= hi:
        return f"{wps:.2f} spoken words/s outside {lo}-{hi} ({spoken_words} words in {raw_seconds:.2f}s)"
    return None


def block_gate(spoken_words: int, raw_seconds: float) -> Optional[str]:
    """None when one call's audio is plausible, else why not."""
    if raw_seconds >= TRUNCATION_SECONDS:
        return f"truncated: {raw_seconds:.2f}s raw ≥ {TRUNCATION_SECONDS}s (Chatterbox stops at 40.0 s)"
    return pace_problem(spoken_words, raw_seconds)


def estimate_seconds(text: str) -> float:
    return tm.spoken_word_count(text) / NATURAL_WPS


def _partition(counts: Sequence[int], k: int) -> List[int]:
    """Cut points splitting `counts` into k contiguous runs of about equal sum (each non-empty)."""
    total = float(sum(counts))
    cuts: List[int] = []
    acc = 0
    for j, c in enumerate(counts[:-1]):
        acc += c
        boundary = total * (len(cuts) + 1) / k
        remaining_items = len(counts) - (j + 1)
        remaining_cuts = k - 1 - len(cuts)
        if remaining_cuts <= 0:
            break
        nxt = acc + counts[j + 1]
        if abs(acc - boundary) <= abs(nxt - boundary) or remaining_items <= remaining_cuts:
            cuts.append(j + 1)
    return cuts


def call_groups(text: str, *, budget: float = SPLIT_ESTIMATE_SECONDS) -> List[str]:
    """The text of each Chatterbox call for one block: the whole block when it is estimated to fit
    `budget`; else the FEWEST runs of whole sentences that each fit, balanced by spoken length (two
    ~20 s calls, never a 37 s call and a 4 s one). A single sentence over the budget stays whole —
    the gate decides. The calls' words concatenate back to the block's words."""
    sents = tm.split_sentences(text)
    total = estimate_seconds(text)
    if total <= budget or len(sents) < 2:
        return [text]
    counts = [tm.spoken_word_count(x) for x in sents]
    k = max(2, -(-int(total * 1000) // int(budget * 1000)))
    while True:
        k = min(k, len(sents))
        cuts = [0] + _partition(counts, k) + [len(sents)]
        groups = [" ".join(sents[a:b]) for a, b in zip(cuts, cuts[1:]) if b > a]
        if k == len(sents) or all(estimate_seconds(g) <= budget for g in groups):
            return groups
        k += 1


def _clause_atoms(sentence: str) -> List[str]:
    """One sentence cut after every safe clause mark: a whitespace token ending in "," ";" ":" or
    a bare "—", never between two figures ("January 26, 2025" stays whole; "$215,938" has no space,
    so it is never a cut). A piece under MIN_CLAUSE_WORDS spoken words joins its neighbour."""
    toks = sentence.split()
    atoms: List[List[str]] = [[]]
    for k, tok in enumerate(toks):
        atoms[-1].append(tok)
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        if nxt is None:
            break
        mark = tok == "—" or (tok[-1] in ",;:" and len(tok) > 1)
        between_figures = len(tok) > 1 and tok[-2].isdigit() and nxt[0].isdigit()
        if mark and not between_figures:
            atoms.append([])
    merged: List[List[str]] = []
    for a in atoms:
        if merged and tm.spoken_word_count(" ".join(merged[-1])) < MIN_CLAUSE_WORDS:
            merged[-1] += a
        else:
            merged.append(list(a))
    if len(merged) > 1 and tm.spoken_word_count(" ".join(merged[-1])) < MIN_CLAUSE_WORDS:
        tail = merged.pop()
        merged[-1] += tail
    return [" ".join(a) for a in merged if a]


def clause_runs(sentence: str, *, budget: Optional[float] = None) -> List[str]:
    """ONE sentence as the fewest balanced runs of whole clauses (`_clause_atoms`) that each fit
    `budget` (FAST_SPLIT_SECONDS by default) — [sentence] when it fits or has no safe cut. The runs'
    words concatenate back to the sentence's words."""
    budget = FAST_SPLIT_SECONDS if budget is None else budget
    if estimate_seconds(sentence) <= budget:
        return [sentence]
    atoms = _clause_atoms(sentence)
    if len(atoms) < 2:
        return [sentence]
    counts = [tm.spoken_word_count(a) for a in atoms]
    k = max(2, -(-int(estimate_seconds(sentence) * 1000) // int(budget * 1000)))
    while True:
        k = min(k, len(atoms))
        cuts = [0] + _partition(counts, k) + [len(atoms)]
        runs = [" ".join(atoms[a:b]) for a, b in zip(cuts, cuts[1:]) if b > a]
        if k == len(atoms) or all(estimate_seconds(r) <= budget for r in runs):
            return runs
        k += 1


def fast_split(text: str, *, budget: Optional[float] = None) -> List[str]:
    """How a call that rendered TOO FAST is voiced again (`_render_call`): shorter calls, because a
    Chatterbox call speaks faster the longer it is (see FAST_SPLIT_SECONDS). First runs of whole
    sentences (`call_groups` at `budget`), then a run that is ONE sentence still over `budget` is cut
    at its clauses (`clause_runs`). [text] when nothing can be cut. Words are conserved and in order."""
    budget = FAST_SPLIT_SECONDS if budget is None else budget
    out: List[str] = []
    for g in call_groups(text, budget=budget):
        if len(tm.split_sentences(g)) == 1:
            out += clause_runs(g, budget=budget)
        else:
            out.append(g)
    # A part under SHORT_CALL_WORDS ("Why not.") would get one seeded try under the short band on its
    # own; it rides with its neighbour instead (the next one, or the previous when it is last).
    merged: List[str] = []
    carry = ""
    for p in out:
        p = f"{carry} {p}" if carry else p
        carry = ""
        if tm.spoken_word_count(p) < SHORT_CALL_WORDS:
            carry = p
        else:
            merged.append(p)
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}"
        else:
            merged.append(carry)
    return merged


def too_fast(spoken_words: int, raw_seconds: float) -> bool:
    """Above the top of its band (`band_for`) — the gate's too-fast half, not a stall or a cut."""
    return raw_seconds > 0 and spoken_words / raw_seconds > band_for(spoken_words)[1]


def halves(text: str) -> List[str]:
    """Two runs of whole sentences with the most even spoken length ([text] when it has one)."""
    sents = tm.split_sentences(text)
    if len(sents) < 2:
        return [text]
    counts = [tm.spoken_word_count(s) for s in sents]
    total = sum(counts)
    best_k, best = 1, None
    acc = 0
    for k in range(1, len(sents)):
        acc += counts[k - 1]
        gap = abs(total - 2 * acc)
        if best is None or gap < best:
            best_k, best = k, gap
    return [" ".join(sents[:best_k]), " ".join(sents[best_k:])]


@dataclass
class Call:
    text: str
    seed: int
    samples: int
    spoken_words: int
    rerendered: bool = False
    first_reason: Optional[str] = None
    audio: Any = field(default=None, repr=False)


@dataclass
class BlockRender:
    i: int
    words: int                     # whitespace words (render.json's "words", informational only)
    calls: List[Call]
    sr: int = SR

    @property
    def samples(self) -> int:
        """Speech samples (the calls' audio, without the pauses between them)."""
        return sum(c.samples for c in self.calls)

    @property
    def spoken_words(self) -> int:
        return sum(c.spoken_words for c in self.calls)

    @property
    def rerendered(self) -> bool:
        return any(c.rerendered for c in self.calls)

    @property
    def first_reason(self) -> Optional[str]:
        return next((c.first_reason for c in self.calls if c.first_reason), None)

    @property
    def audio(self) -> Any:
        return self.calls[0].audio


def _render_call(i: int, text: str, seed: int, synth: Callable[[str, int], Tuple[Any, int]],
                 gate: Callable[[int, float], Optional[str]], sr: int, split: bool,
                 progress: Callable[[str], None], paced: Optional[Callable[[str], int]] = None) -> List[Call]:
    spoken = max(1, tm.spoken_word_count(text))
    audio, samples = synth(text, seed)
    reason = gate(spoken, samples / sr)          # the first render: always the plain gate (v5 review)
    if reason is None:
        return [Call(text, seed, int(samples), spoken, audio=audio)]
    retry = seed + RERENDER_SEED_OFFSET
    # v2's ladder, unchanged: a truncated call as two halves, anything else the same text re-seeded.
    parts = halves(text) if split and samples / sr >= TRUNCATION_SECONDS else [text]
    progress(f"block {i}: {reason} — re-rendering {'as two halves ' if len(parts) > 1 else ''}with seed {retry}")
    out = []
    for k, part in enumerate(parts):
        sp = max(1, tm.spoken_word_count(part))
        s = retry + CALL_SEED_STRIDE * k
        a, n = synth(part, s)
        # a half is NEW text on its only render: the plain gate, as in v2 (never judged on the paced count)
        again = _judge_rerender(i, gate, part, sp, n / sr, paced if len(parts) == 1 else None, s, progress)
        if again:
            if len(parts) == 1 and split and too_fast(sp, n / sr):
                return _render_fast_split(i, text, seed, synth, gate, sr, progress,
                                          first_reason=reason, reseed_reason=again, paced=paced)
            raise BlockGateFailed(i, f"{again} (also on the first render: {reason})")
        out.append(Call(part, s, int(n), sp, rerendered=True, first_reason=reason, audio=a))
    return out


def _render_fast_split(i: int, text: str, seed: int, synth: Callable[[str, int], Tuple[Any, int]],
                       gate: Callable[[int, float], Optional[str]], sr: int,
                       progress: Callable[[str], None], *, first_reason: str, reseed_reason: str,
                       paced: Optional[Callable[[str], int]] = None) -> List[Call]:
    """The last rung (pipeline v4): a call that failed its first render (any reason but truncation, which
    takes `halves`) and whose same-text re-seed then ran TOO FAST, voiced as `fast_split`'s shorter
    calls, part k tried with seed + o + CALL_SEED_STRIDE * k for each o in SPLIT_SEED_OFFSETS until one
    passes. Nothing to cut (one sentence, v5) → the SAME text tried with those seeds."""
    parts = fast_split(text)
    how = f"as {len(parts)} shorter calls" if len(parts) > 1 else "with more seeds (nothing to cut)"
    progress(f"block {i}: same-text re-render too fast ({reseed_reason}) — re-rendering {how}")
    out = []
    for k, part in enumerate(parts):
        sp = max(1, tm.spoken_word_count(part))
        tried = []
        for j, o in enumerate(SPLIT_SEED_OFFSETS):
            s = seed + o + CALL_SEED_STRIDE * k
            a, n = synth(part, s)
            # a shorter call's FIRST render is new text: the plain gate; the paced count only from its
            # second seed, or on the whole text (nothing to cut: rendered twice already)
            judge_paced = paced if (len(parts) == 1 or j > 0) else None
            again = _judge_rerender(i, gate, part, sp, n / sr, judge_paced, s, progress)
            if again is None:
                out.append(Call(part, s, int(n), sp, rerendered=True, first_reason=first_reason, audio=a))
                break
            tried.append(f"seed {s}: {again}")
        else:
            what = f"shorter call {k + 1}/{len(parts)}" if len(parts) > 1 else "every further seed"
            raise BlockGateFailed(i, f"{what} failed ({'; '.join(tried)}) "
                                     f"(also on the first render: {first_reason}; same-text re-render: "
                                     f"{reseed_reason})")
    return out


def render_blocks(blocks: Sequence[Mapping[str, Any]], synth: Callable[[str, int], Tuple[Any, int]], *,
                  seed: int = SEED, gate: Callable[[int, float], Optional[str]] = block_gate, sr: int = SR,
                  split: bool = True, progress: Callable[[str], None] = lambda s: None,
                  on_block: Callable[["BlockRender"], None] = lambda b: None,
                  paced: Optional[Callable[[str], int]] = None) -> List[BlockRender]:
    """Render every block through `synth(text, seed) -> (audio, samples)`, gating each call (see
    the module docstring). Pure orchestration — the torch calls live in `synth` — so the gate, the
    split and the seeds are tested without a model. Kokoro passes its own `gate` and `split=False`.
    `on_block` gets each block as soon as it is rendered (the parts save it there)."""
    out: List[BlockRender] = []
    t0 = time.monotonic()
    for n, block in enumerate(blocks):
        i = int(block["i"])
        text = str(block["text"])
        calls: List[Call] = []
        for k, part in enumerate(call_groups(text) if split else [text]):
            calls += _render_call(i, part, seed + i + CALL_SEED_STRIDE * k, synth, gate, sr, split, progress, paced)
        b = BlockRender(i=i, words=len(text.split()), calls=calls, sr=sr)
        on_block(b)
        out.append(b)
        progress(f"block {n + 1}/{len(blocks)} i={i} {b.samples / sr:.1f}s raw in {len(calls)} call(s) "
                 f"({b.spoken_words / max(b.samples / sr, 1e-9):.2f} w/s){' re-rendered' if b.rerendered else ''} "
                 f"elapsed {time.monotonic() - t0:.0f}s")
    return out


@dataclass(frozen=True)
class Plan:
    atempo: float                  # the tempo pass applied (ATEMPO_RANGE-clamped)
    native_wpm: float              # SPOKEN words per minute of the raw speech
    pause_samples: int             # between blocks (pre-tempo)
    sent_pause_samples: int        # between the calls of one split block (pre-tempo)
    offsets: Tuple[int, ...]       # each block's first sample in the PRE-tempo assembly
    lengths: Tuple[int, ...]       # each block's samples, its inner pauses included
    total_samples: int
    atempo_wanted: float = 1.0     # TARGET_WPM / native before the clamp

    @property
    def clamped(self) -> bool:
        """Did ATEMPO_RANGE change the tempo the pace asked for?"""
        return abs(self.atempo - self.atempo_wanted) > 1e-9


def plan_words(blocks: Sequence[Mapping[str, Any]]) -> List[int]:
    """The tempo plan's word count per block: the words the voice SAYS (`timings.spoken_word_count`;
    "$574.8 billion" is eight), never whitespace tokens — see the module docstring (W44)."""
    return [tm.spoken_word_count(str(b["text"])) for b in blocks]


def assemble_plan(lengths: Sequence[Union[int, Sequence[int]]], words: Sequence[int], *,
                  target_wpm: int = TARGET_WPM, sr: int = SR, block_pause: float = BLOCK_PAUSE,
                  sent_pause: float = SENT_PAUSE) -> Plan:
    """clone_learn_audio.synth_clip's maths: native wpm from `words` (each block's SPOKEN words —
    `plan_words`) over the raw SPEECH (pauses excluded), atempo = target / native clamped to
    ATEMPO_RANGE (the unclamped value kept as `atempo_wanted`), pauses sized pre-tempo, none after
    the last. `lengths[b]` is block b's speech samples, or the list of its calls' samples when it
    was split. No speech or no words → atempo 1.0 (nothing to measure, nothing to correct)."""
    parts = [[int(x)] if isinstance(x, int) else [int(y) for y in x] for x in lengths]
    speech = sum(sum(p) for p in parts)
    total_words = sum(int(w) for w in words)
    native_wpm = (total_words / (speech / sr) * 60) if speech else float(target_wpm)
    wanted = (target_wpm / native_wpm) if native_wpm else 1.0
    atempo = max(ATEMPO_RANGE[0], min(ATEMPO_RANGE[1], wanted)) if native_wpm else 1.0
    pause = int(round(block_pause * atempo * sr))
    inner = int(round(sent_pause * atempo * sr))
    offsets, block_lengths = [], []
    t = 0
    for k, p in enumerate(parts):
        offsets.append(t)
        length = sum(p) + inner * max(0, len(p) - 1)
        block_lengths.append(length)
        t += length + (pause if k < len(parts) - 1 else 0)
    return Plan(atempo=atempo, native_wpm=native_wpm, pause_samples=pause, sent_pause_samples=inner,
                offsets=tuple(offsets), lengths=tuple(block_lengths), total_samples=t, atempo_wanted=wanted)


def final_seconds(raw_samples: int, plan: Plan, sr: int = SR) -> float:
    """A pre-tempo sample position → seconds in the final (tempo-corrected) file."""
    return raw_samples / sr / plan.atempo


def encode_command(wav: Path, out: Path, atempo: float, *, ffmpeg: str = "ffmpeg") -> List[str]:
    """The script's encode (atempo + AAC 96k) plus +faststart; the bitexact flags and the comment
    change no audio, they make a re-render of the same input byte-identical (content-addressed path)."""
    return [ffmpeg, "-nostdin", "-y", "-loglevel", "error", "-i", str(wav),
            "-filter:a", f"atempo={atempo:.5f}", "-c:a", "aac", "-b:a", "96k",
            "-map_metadata", "-1", "-metadata", f"comment={PIPELINE_VERSION}",
            "-fflags", "+bitexact", "-flags:a", "+bitexact", "-movflags", "+faststart", str(out)]


def leading_silence_seconds(samples: Any, sr: int, *, rms: float = 0.02, frame: float = 0.01) -> float:
    """Seconds before the first 10 ms frame whose RMS reaches `rms` (verify_learn_voice's silence
    floor) — where the voice starts inside a block's raw audio. `samples` is a 1-D numpy array."""
    import numpy as np

    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    n = max(1, int(frame * sr))
    usable = (len(x) // n) * n
    if usable == 0:
        return 0.0
    frames = x[:usable].reshape(-1, n)
    voiced = np.nonzero(np.sqrt((frames ** 2).mean(axis=1)) >= rms)[0]
    return float(voiced[0] * n / sr) if len(voiced) else float(len(x) / sr)


def ref_sha256(path: Path = REF) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def block_record(b: BlockRender, offset: int, length: int, sr: int = SR) -> Dict[str, Any]:
    """One block of render.json. raw_* describe the block's span in the PRE-tempo assembly (its inner
    pauses included — what the aligner's window needs); words_per_sec is over its speech only."""
    speech = b.samples / sr
    return {
        "i": b.i, "words": b.words, "spoken_words": b.spoken_words,
        "raw_offset": offset, "raw_samples": length, "raw_seconds": round(speech, 3),
        "words_per_sec": round(b.spoken_words / speech, 3) if b.samples else 0.0,
        "rerendered": b.rerendered, "first_reason": b.first_reason, "seed": b.calls[0].seed,
        "calls": [{"raw_seconds": round(c.samples / sr, 3), "spoken_words": c.spoken_words,
                   "words_per_sec": round(c.spoken_words / (c.samples / sr), 3) if c.samples else 0.0,
                   "seed": c.seed, "rerendered": c.rerendered} for c in b.calls],
        "max_call_seconds": round(max(c.samples for c in b.calls) / sr, 3),
    }


# ── the render (child process only) ──────────────────────────────────────────


def _text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def part_path(out_dir: Path, i: int) -> Path:
    return Path(out_dir) / PARTS_DIR / f"block-{int(i):04d}.npz"


def save_block(out_dir: Path, b: BlockRender, text: str, emotion: float) -> Path:
    """Write one finished block (its calls' audio and what it was rendered from) atomically, so a
    child killed mid-write leaves no half file a later child would read."""
    import numpy as np

    path = part_path(out_dir, b.i)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"i": b.i, "words": b.words, "sr": b.sr, "text_sha256": _text_sha(text), "emotion_adv": emotion,
            "pipeline": PIPELINE_VERSION,
            "calls": [{"text": c.text, "seed": c.seed, "samples": c.samples, "spoken_words": c.spoken_words,
                       "rerendered": c.rerendered, "first_reason": c.first_reason} for c in b.calls]}
    arrays = {f"audio_{k}": np.asarray(c.audio, dtype=np.float32).reshape(-1) for k, c in enumerate(b.calls)}
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as f:
        np.savez(f, meta=np.frombuffer(json.dumps(meta).encode("utf-8"), dtype=np.uint8), **arrays)
    tmp.replace(path)
    return path


def load_block(out_dir: Path, block: Mapping[str, Any]) -> Optional[Tuple[BlockRender, float]]:
    """The saved render of `block` and the emotion it was rendered at, or None when there is none or
    it cannot be trusted: unreadable, another text, another pipeline, or audio of the wrong length
    (WARNING) — the block is then rendered again, never stitched in."""
    import numpy as np

    i = int(block["i"])
    path = part_path(out_dir, i)
    if not path.is_file():
        return None
    try:
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(bytes(z["meta"]).decode("utf-8"))
            calls = [Call(text=str(c["text"]), seed=int(c["seed"]), samples=int(c["samples"]),
                          spoken_words=int(c["spoken_words"]), rerendered=bool(c["rerendered"]),
                          first_reason=c.get("first_reason"), audio=np.array(z[f"audio_{k}"], dtype=np.float32))
                     for k, c in enumerate(meta["calls"])]
        problem = None
        if meta.get("pipeline") != PIPELINE_VERSION:
            problem = f"pipeline {meta.get('pipeline')!r}"
        elif meta.get("text_sha256") != _text_sha(str(block["text"])) or int(meta.get("i", -1)) != i:
            problem = "another text"
        elif not calls or any(c.samples != int(c.audio.shape[0]) for c in calls):
            problem = "audio of the wrong length"
        if problem is not None:
            logger.warning("saved block %d is not usable (%s) — rendering it again", i, problem)
            return None
        return BlockRender(i=i, words=int(meta["words"]), calls=calls, sr=int(meta["sr"])), float(meta["emotion_adv"])
    except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile) as e:
        logger.warning("saved block %d is unreadable (%s: %s) — rendering it again", i, type(e).__name__, e)
        return None


def load_voice_model(job: Mapping[str, Any], *, threads: int,
                     progress: Callable[[str], None] = print) -> Tuple[Callable[[str, int], Tuple[Any, int]], float]:
    """Load Chatterbox with the job's frozen voice; return `synth(text, seed) -> (audio, samples)`
    and the prepared emotion. Asserts the prepared `conds.t3.emotion_adv` IS the job's exaggeration
    before any block is rendered."""
    import numpy as np
    import torch
    from chatterbox.tts import ChatterboxTTS

    voice = voice_params(job.get("voice") or {})
    if ref_sha256() != REF_SHA256:
        raise VoiceUnsupported(f"{REF.name} does not match its pinned sha256 — the image is not the reviewed one")
    torch.set_num_threads(threads)
    torch.set_num_interop_threads(max(1, min(threads, 2)))
    t0 = time.monotonic()
    model = ChatterboxTTS.from_pretrained(device="cpu")
    model.prepare_conditionals(str(REF), exaggeration=voice.exaggeration)
    emotion = float(model.conds.t3.emotion_adv.reshape(-1)[0])
    if abs(emotion - voice.exaggeration) > 1e-6:
        raise VoiceUnsupported(f"prepared emotion_adv {emotion} != exaggeration {voice.exaggeration}")
    progress(f"model loaded in {time.monotonic() - t0:.0f}s; emotion_adv={emotion}")

    def synth(text: str, seed: int) -> Tuple[Any, int]:
        torch.manual_seed(seed)
        wav = model.generate(text, exaggeration=voice.exaggeration, cfg_weight=voice.cfg_weight)
        audio = wav.detach().cpu().numpy().astype(np.float32).reshape(-1)
        return audio, int(audio.shape[0])

    return synth, emotion


def part_range(job: Mapping[str, Any]) -> Tuple[int, int]:
    """The [start, end) slice of the job's blocks a `render_part` child renders."""
    n = len(job["blocks"])
    raw = job.get("part")
    if not (isinstance(raw, (list, tuple)) and len(raw) == 2
            and all(isinstance(x, int) and not isinstance(x, bool) for x in raw)
            and 0 <= raw[0] < raw[1] <= n):
        raise ValueError(f"render_part needs part=[start, end) inside 0..{n}, got {raw!r}")
    return int(raw[0]), int(raw[1])


def render_saved(job: Mapping[str, Any], out_dir: Path, blocks: Sequence[Mapping[str, Any]], *, threads: int,
                 progress: Callable[[str], None] = print,
                 load_model: Optional[Callable[..., Tuple[Callable[[str, int], Tuple[Any, int]], float]]] = None
                 ) -> Tuple[List[BlockRender], List[float], int]:
    """`blocks` rendered, in order: each one from its saved part when there is one, the rest rendered
    now (the model is loaded only if any is missing; `load_model` defaults to `load_voice_model`)
    and saved as each finishes. Returns the renders, every block's emotion, and how many were
    rendered now."""
    saved = {int(b["i"]): load_block(out_dir, b) for b in blocks}
    todo = [b for b in blocks if saved[int(b["i"])] is None]
    if todo:
        synth, emotion = (load_model or load_voice_model)(job, threads=threads, progress=progress)
        texts = {int(b["i"]): str(b["text"]) for b in todo}
        fresh = render_blocks(todo, synth, seed=int(job.get("seed") or SEED), progress=progress,
                              on_block=lambda b: save_block(out_dir, b, texts[b.i], emotion),
                              paced=paced_word_count)
        for b in fresh:
            saved[b.i] = (b, emotion)
    pairs = [saved[int(b["i"])] for b in blocks]
    return [p[0] for p in pairs], [p[1] for p in pairs], len(todo)


def render_part(job: Mapping[str, Any], out_dir: Path, *, threads: int,
                progress: Callable[[str], None] = print) -> Dict[str, Any]:
    """Render (and save) the job's blocks [start, end) — one bounded slice per child process."""
    start, end = part_range(job)
    t0 = time.monotonic()
    rendered, _, fresh = render_saved(job, out_dir, list(job["blocks"])[start:end], threads=threads,
                                      progress=progress)
    peak = peak_rss_mb()
    progress(f"part {start}-{end}: {fresh} rendered, {len(rendered) - fresh} already saved, peak {peak} MB")
    return {"engine": "chatterbox", "pipeline": PIPELINE_VERSION, "part": [start, end], "rendered": fresh,
            "reused": len(rendered) - fresh, "peak_rss_mb": peak, "wall_seconds": round(time.monotonic() - t0, 1)}


def peak_rss_mb() -> Optional[int]:
    """This process's peak resident memory in MB (Linux reports KB, macOS bytes), or None: logged per
    part so the margin under the container's limit is visible, not guessed."""
    try:
        import resource
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (ImportError, OSError, ValueError):
        return None
    return int(raw / (1024 * 1024 if sys.platform == "darwin" else 1024))


def render(job: Mapping[str, Any], out_dir: Path, *, threads: int,
           progress: Callable[[str], None] = print) -> Dict[str, Any]:
    """Assemble and encode the job's blocks into narration.m4a (rendering any block no part saved).
    Returns the render.json body (per block: raw offset/length, words/s, its calls, leading silence)."""
    import numpy as np
    import soundfile as sf

    voice = voice_params(job.get("voice") or {})
    t0 = time.monotonic()
    t_render = time.monotonic()
    rendered, emotions, _fresh = render_saved(job, out_dir, list(job["blocks"]), threads=threads, progress=progress)
    render_seconds = time.monotonic() - t_render
    if any(abs(e - voice.exaggeration) > 1e-6 for e in emotions):
        raise VoiceUnsupported(f"a block was rendered at emotion_adv {sorted(set(emotions))}, the job asks "
                               f"{voice.exaggeration}")
    emotion = emotions[0] if emotions else voice.exaggeration

    plan = assemble_plan([[c.samples for c in b.calls] for b in rendered], plan_words(job["blocks"]),
                         target_wpm=voice.target_wpm)
    if plan.clamped:
        logger.warning("tempo clamped: the pace asks atempo %.4f (native %.1f spoken wpm, target %d) — applied "
                       "%.4f (ATEMPO_RANGE %s); the file lands off-target and its pace band decides",
                       plan.atempo_wanted, plan.native_wpm, voice.target_wpm, plan.atempo, ATEMPO_RANGE)
        progress(f"tempo clamped: wanted atempo {plan.atempo_wanted:.4f}, applied {plan.atempo:.4f}")
    block_pause = np.zeros(plan.pause_samples, dtype=np.float32)
    inner_pause = np.zeros(plan.sent_pause_samples, dtype=np.float32)
    parts: List[Any] = []
    for k, b in enumerate(rendered):
        for j, c in enumerate(b.calls):
            parts.append(c.audio)
            if j < len(b.calls) - 1:
                parts.append(inner_pause)
        if k < len(rendered) - 1:
            parts.append(block_pause)
    full = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    raw_wav = out_dir / "narration.raw.wav"
    sf.write(str(raw_wav), full, SR, subtype="FLOAT")
    m4a = out_dir / "narration.m4a"
    res = subprocess.run(encode_command(raw_wav, m4a, plan.atempo), capture_output=True, text=True,
                         timeout=ENCODE_TIMEOUT_SECONDS)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg encode failed ({res.returncode}): {res.stderr[-400:]}")
    raw_wav.unlink(missing_ok=True)
    blocks_out = []
    for b, off, length in zip(rendered, plan.offsets, plan.lengths):
        rec = block_record(b, off, length)
        rec["lead_silence"] = round(leading_silence_seconds(b.audio, SR), 3)
        blocks_out.append(rec)
    return {
        "engine": "chatterbox", "pipeline": PIPELINE_VERSION, "sample_rate": SR,
        "atempo": plan.atempo, "atempo_wanted": round(plan.atempo_wanted, 5), "atempo_clamped": plan.clamped,
        "atempo_range": list(ATEMPO_RANGE), "tempo_words": "spoken",
        "native_wpm": round(plan.native_wpm, 3), "pause_samples": plan.pause_samples,
        "sent_pause_samples": plan.sent_pause_samples,
        "emotion_adv": emotion, "exaggeration": voice.exaggeration, "cfg_weight": voice.cfg_weight,
        "target_wpm": voice.target_wpm, "audio": m4a.name, "render_seconds": round(render_seconds, 1),
        "wall_seconds": round(time.monotonic() - t0, 1), "blocks": blocks_out,
    }
