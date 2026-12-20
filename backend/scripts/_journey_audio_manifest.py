"""Which recording the Journey's word timings were measured on.

Why this exists (2026-12-20): every one of the 207 narration clips live in `journey-media` was about
10% LONGER than the file of the same name in `backend/data/journey_audio/`. The clips had been
re-rendered locally after the upload, `align_journey_audio.py` measured the local ones, and
`seed_journey.py` skips a clip whose NAME is already in the bucket, so the faster timings were published
over the slower voice. In the app the highlighted word ran up to 1.7 s ahead of the narrator. Nothing
failed and no test could see it, because neither file said which recording the numbers came from.

`data/journey_audio_manifest.json` now does: clip name -> {"bytes", "md5", "seconds", "words"} of the exact
file the timings were measured on, "words" being a hash of the sentence it was measured against. The aligner writes it, and the seeder refuses to publish timings beside a
different recording. Pure and import-light on purpose: no torch, no Supabase.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Mapping, Optional

MANIFEST_PATH = Path(__file__).resolve().parents[1] / "data/journey_audio_manifest.json"


def fingerprint(blob: bytes) -> dict:
    return {"bytes": len(blob), "md5": hashlib.md5(blob).hexdigest()}


def spoken_hash(text: str) -> str:
    """The spoken words only: markup, case and punctuation can change without a new recording."""
    words = re.findall(r"[a-z0-9&%$']+", (text or "").replace("**", "").replace("\u2019", "'").lower())
    return hashlib.md5(" ".join(words).encode()).hexdigest()


def object_fingerprint(item: Mapping) -> Optional[dict]:
    """The same two facts from a Storage listing row (its eTag is the md5 of a single-part upload)."""
    meta = item.get("metadata") or {}
    size = meta.get("size")
    if not isinstance(size, int) or isinstance(size, bool):
        return None
    return {"bytes": size, "md5": str(meta.get("eTag") or "").strip('"')}


def same_recording(a: Optional[Mapping], b: Optional[Mapping]) -> bool:
    """True only when both are known and equal. A multipart eTag ("…-3") is not an md5, so it is
    ignored and the size decides; two different renders practically never share a byte count."""
    if not a or not b or a.get("bytes") != b.get("bytes"):
        return False
    ma, mb = str(a.get("md5") or ""), str(b.get("md5") or "")
    if len(ma) == 32 and len(mb) == 32:
        return ma == mb
    return True


def load(path: Path = MANIFEST_PATH) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def save(manifest: Mapping, path: Path = MANIFEST_PATH) -> None:
    path.write_text(json.dumps(dict(sorted(manifest.items())), indent=1) + "\n")


def timing_problems(lessons: list, manifest: Mapping, live: Mapping, local: Mapping,
                    *, force: bool) -> list[str]:
    """Clips whose stored timings do not belong to the recording this seed would leave live.

    `live` / `local`: clip name -> fingerprint. A clip already live is kept unless `force` re-uploads
    it, exactly as `seed_journey.upload_audio` decides. A clip in neither place is not a timing
    problem (its card simply has no audio).
    """
    out = []
    for lesson in lessons:
        for card in lesson.get("cards") or []:
            clip = card.get("audioClip")
            if not clip or not card.get("readAlongWords"):
                continue
            will_serve = local.get(clip) if (clip in local and (force or clip not in live)) \
                else live.get(clip)
            if will_serve is None:
                continue
            if clip not in manifest:
                out.append(f"{clip}: no record of which recording its timings were measured on")
            elif not same_recording(manifest[clip], will_serve):
                out.append(f"{clip}: timings were measured on another recording "
                           f"({manifest[clip].get('bytes')} bytes, live will be {will_serve['bytes']})")
            elif manifest[clip].get("words") != spoken_hash(card.get("text") or ""):
                out.append(f"{clip}: its words changed since it was recorded and measured")
    return out
