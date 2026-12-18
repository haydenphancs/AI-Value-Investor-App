"""Put a RE-narrated article's read-along back into BOTH Money Moves bundles (identical bytes).

For an article that is already in the bundle and was re-voiced on Railway: `learn_catalog_fetch.py --yes`
writes `data/money_moves_drafts/<slug>.json`; this copies only its narration fields into the two bundles.
(`integrate.py` is the other case: appending a new article.) Local files only; never touches production.

    cd backend && python3 data/money_moves_drafts/replace_in_bundle.py <slug>

Refuses when the two bundles differ, when the draft's wording is not the bundle's, or when a block came
back with no read-along.
"""
import json
import sys
from pathlib import Path

SCR = Path(__file__).resolve().parent
REPO = SCR.parents[2]
BUNDLES = [REPO / "frontend/ios/ios/Resources/MoneyMoves/money_moves.json", REPO / "backend/data/money_moves.json"]
SPANS = ("readAlong", "itemsReadAlong")
TOP = ("audioDurationSeconds", "hasAudioVersion")


def wording(article: dict) -> dict:
    """The article without its narration fields."""
    out = {k: v for k, v in article.items() if k not in TOP + ("audioUrl",)}
    out["sections"] = [{**s, "content": [{k: v for k, v in b.items() if k not in SPANS} for b in s["content"]]}
                       for s in article["sections"]]
    return out


def apply(bundle: dict, draft: dict, slug: str) -> None:
    found = [a for a in bundle["articles"] if a["slug"] == slug]
    if len(found) != 1 or draft.get("slug") != slug:
        raise SystemExit(f"{slug}: {len(found)} in the bundle; the draft is {draft.get('slug')!r}")
    article = found[0]
    if wording(article) != wording(draft):
        raise SystemExit(f"{slug}: the draft's wording is not the bundle's — re-narrate from the bundle")
    if not isinstance(draft.get("audioDurationSeconds"), int) or draft.get("hasAudioVersion") is not True:
        raise SystemExit(f"{slug}: the draft carries no narration — run scripts/learn_catalog_fetch.py --yes first")
    for s, ds in zip(article["sections"], draft["sections"]):
        for b, db in zip(s["content"], ds["content"]):
            spans = {k: db[k] for k in SPANS if db.get(k)}
            if not spans and (b.get("text") or b.get("items")):
                raise SystemExit(f"{slug}: no read-along on '{(b.get('text') or b['items'][0])[:50]}'")
            for k in SPANS:
                b.pop(k, None)
            b.update(spans)
    for k in TOP:
        article[k] = draft[k]


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(__doc__)
    slug = sys.argv[1]
    raw = BUNDLES[0].read_text(encoding="utf-8")
    if raw != BUNDLES[1].read_text(encoding="utf-8"):
        raise SystemExit("the two bundles differ — fix that first")
    data = json.loads(raw)
    apply(data, json.loads((SCR / f"{slug}.json").read_text(encoding="utf-8")), slug)
    out = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    for path in BUNDLES:
        path.write_text(out, encoding="utf-8")
    print(f"{slug}: read-along and duration written to both bundles")


if __name__ == "__main__":
    main()
