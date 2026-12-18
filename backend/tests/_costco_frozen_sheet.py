"""The Costco article as it read until 2026-12-18, for the suites that replay text written from it.

The article was corrected that day (its profit claim and its unsourced figures went:
`documents/money_moves_sources.md`). The recorded writer drafts and the number twins in the suites that import
this were written from the OLD fact sheet ("around 15%", "above 90%", "$1.50"), and they still test the
validators, so they are judged against the sheet they came from. The drafts themselves are never edited.

Importing `costco_as_recorded` turns it on for that module only; every other item stays the live one.
"""
import json
from functools import lru_cache
from pathlib import Path
from unittest import mock

import pytest

from app.services.marketing import content_pool

KEY = "money_moves:costcos-membership-magic"
_FROZEN = Path(__file__).resolve().parent / "data" / "costco_article_before_2026_12_18.json"


@lru_cache(maxsize=1)
def frozen_item() -> content_pool.ContentItem:
    """The old article through the real pool builder, beside today's other items."""
    old = json.loads(_FROZEN.read_text(encoding="utf-8"))
    real_read = content_pool._read

    def read(path, top_key):
        rows = real_read(path, top_key)
        return [old if r.get("slug") == old["slug"] else r for r in rows]

    with mock.patch.object(content_pool, "_read", read):
        item = content_pool.load_corpus.__wrapped__()[KEY]
    assert "around fifteen percent" in item.fact_text or "15%" in item.fact_text, "the frozen text was not used"
    return item


@pytest.fixture(autouse=True)
def costco_as_recorded(monkeypatch):
    live = content_pool.get_item
    monkeypatch.setattr(content_pool, "get_item", lambda key: frozen_item() if key == KEY else live(key))
