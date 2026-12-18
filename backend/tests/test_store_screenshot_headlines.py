"""The App Store screenshots with headlines (`scripts/build_store_screenshots.py`, 2026-12-18).

The store reads them as claims about the app, so the words are checked, and the files are checked
against what App Store Connect accepts.
"""

import importlib.util
import re
from pathlib import Path

import pytest
from PIL import Image

from app.services.marketing import compliance

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/build_store_screenshots.py"


def _load():
    spec = importlib.util.spec_from_file_location("build_store_screenshots", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shots = _load()


def test_one_headline_per_capture_in_the_owners_order():
    assert list(shots.HEADLINES) == [
        "01-home", "02-updates", "03-research", "04-tracking", "04b-portfolio", "05-wiser"]
    assert sorted(p.stem for p in shots.SRC.glob("*.png")) == list(shots.HEADLINES)


@pytest.mark.parametrize("name", list(shots.HEADLINES))
def test_a_headline_claims_nothing_it_cannot_prove(name):
    text = " ".join(shots.HEADLINES[name])
    assert not re.search(r"[0-9%$]", text) and len(text) <= 40
    assert not re.search(r"\b(free|best|beat|profit|win|guarantee\w*|signal\w*|buy|sell)\b", text, re.I)
    assert not compliance.scan_text("headline", compliance.clean(text), allow_emoji=True)


@pytest.mark.parametrize("name", list(shots.HEADLINES))
def test_the_files_are_what_the_store_accepts(name):
    with Image.open(shots.OUT / f"{name}.png") as image:
        assert image.size == (1320, 2868) and image.mode == "RGB"  # no transparency allowed


def test_a_headline_that_does_not_fit_is_refused_not_cut():
    with pytest.raises(ValueError, match="too long"):
        shots._fitting_font(("word " * 20, "x"))
    with pytest.raises(ValueError, match="expected a"):
        shots.compose(Image.new("RGB", (1206, 1206)), ("a", "b"))
    with pytest.raises(ValueError, match="expected a"):
        shots.compose(Image.new("RGB", (603, 1311)), ("a", "b"))  # right shape, would be blown up
    assert shots.compose(Image.new("RGB", (1206, 2622)), ("a", "b")).size == shots.SIZE
