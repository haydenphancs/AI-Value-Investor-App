"""Make backend/data/journey_audio/ hold exactly the recordings the app plays.

The aligner measures word timings on these local files, so a local clip that differs from the live one
publishes a highlight that runs ahead of or behind the voice (2026-12-20: all 207 did, by ~10%). This
lists `journey-media` (private since migration 128, so with the SERVICE-ROLE client), compares size and
md5, and downloads every clip that is missing or different. A replaced file is kept beside it as
`<clip>.<md5 start>.m4a.local`. 🔴 It stops instead of replacing when the live clip is the very recording
the manifest was measured on: then a different local file is a NEW recording someone just made, and
swapping the old one back in would publish the new sentence over the old voice. A local clip the bucket does not have (a new lesson) is left alone. Read-only
against Supabase.

`align_journey_audio.py` runs this first. It is its own script because the aligner runs in venv_clone
(torch), which has no supabase package, and this runs in the main venv.

Usage (from backend/):
    ./venv/bin/python scripts/sync_journey_audio.py            # every clip
    ./venv/bin/python scripts/sync_journey_audio.py mr_market  # clip-name prefix
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _journey_audio_manifest as jm  # noqa: E402

BUCKET = "journey-media"
AUDIO_DIR = BACKEND / "data/journey_audio"


def live_fingerprints(storage) -> dict[str, dict]:
    """clip name -> fingerprint for every readable .m4a in the bucket. Raises if it is empty."""
    out = {}
    for row in storage.list("audio", {"limit": 2000}):
        fp = jm.object_fingerprint(row)
        if fp and str(row.get("name") or "").endswith(".m4a"):
            out[row["name"][:-4]] = fp
    if not out:
        raise SystemExit(f"sync_journey_audio: {BUCKET}/audio listed no clips; refusing to guess.")
    return out


def sync(storage, audio_dir: Path, prefix: str = "", manifest: dict | None = None) -> tuple[int, int]:
    """Returns (already identical, fetched). Raises rather than leave a clip it could not verify."""
    audio_dir.mkdir(parents=True, exist_ok=True)
    manifest = manifest or {}
    same = fetched = 0
    for clip, live in sorted(live_fingerprints(storage).items()):
        if not clip.startswith(prefix):
            continue
        local = audio_dir / f"{clip}.m4a"
        mine = jm.fingerprint(local.read_bytes()) if local.exists() else None
        if jm.same_recording(mine, live):
            same += 1
            continue
        if mine and jm.same_recording(manifest.get(clip), live):
            raise SystemExit(f"sync_journey_audio: {clip}.m4a is a new recording (the live one is the "
                             "one already measured). To publish it: align_journey_audio.py --local "
                             f"{clip}, then seed_journey.py --force. To drop it, delete the file.")
        blob = storage.download(f"audio/{clip}.m4a")
        if not jm.same_recording(jm.fingerprint(blob or b""), live):
            raise SystemExit(f"sync_journey_audio: {clip} downloaded {len(blob or b'')} bytes, the "
                             f"listing says {live['bytes']}. Nothing replaced; run it again.")
        if mine:
            kept = local.with_name(f"{clip}.{mine['md5'][:8]}.m4a.local")
            local.replace(kept)
            print(f"    {clip}: the local clip was another recording, kept as {kept.name}")
        local.write_bytes(blob)
        fetched += 1
    return same, fetched


def main() -> None:
    from app.database import get_supabase

    prefix = next((a for a in sys.argv[1:] if not a.startswith("-")), "")
    same, fetched = sync(get_supabase().storage.from_(BUCKET), AUDIO_DIR, prefix, jm.load())
    print(f"journey audio: {same} clip(s) already match the app, {fetched} fetched")


if __name__ == "__main__":
    from _cli_flags import check_flags

    check_flags(sys.argv, known=set(), doc=__doc__)
    main()
