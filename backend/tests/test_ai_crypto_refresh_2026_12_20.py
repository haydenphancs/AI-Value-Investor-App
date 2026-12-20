"""A coin's stored AI texts are rewritten after 30 days (owner 2026-12-20: "yes. do it").

They were kept for good, so "planned for March" outlived March. The reader always gets the stored
text at once; the stored text stands unless the new one is complete; and nothing here may turn one
view, or one outage, into a run of paid calls. Hermetic: a fake table and a fake model.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services import crypto_service as crypto
from tests.test_ai_snapshots_2026_12_20 import _SECTIONS, _Gemini, _clean_state, _drain, _four  # noqa: F401

NOW = datetime.now(timezone.utc)
ARGS = dict(symbol="BTC", crypto_name="Bitcoin", profile_meta=crypto._CRYPTO_PROFILES["BTC"])
OLD = "The stored text of this section, long enough to be shown."


def _rows(days=40, **over):
    at = (NOW - timedelta(days=days)).isoformat()
    return [{"category": c, "paragraphs": [OLD], "generated_at": at, **over} for c in _SECTIONS]


class _Table:
    """`crypto_snapshots`: one select, one upsert."""

    def __init__(self, rows, read_error=None, write_error=None):
        self.rows, self.read_error, self.write_error = rows, read_error, write_error
        self.upserts, self.reads, self._op = [], 0, None

    def table(self, name):
        assert name == "crypto_snapshots"
        return self

    def select(self, columns):
        assert "generated_at" in columns
        self._op = "read"
        return self

    def eq(self, column, value):
        return self

    def upsert(self, rows, on_conflict):
        assert on_conflict == "symbol,category"
        self._op, self._new = "write", rows
        return self

    def execute(self):
        if self._op == "read":
            self.reads += 1
            if self.read_error:
                raise self.read_error
            return type("R", (), {"data": self.rows})()
        if self.write_error:
            raise self.write_error
        self.upserts.append(self._new)
        self.rows = [dict(r) for r in self._new]
        return type("R", (), {"data": self._new})()


def _svc(monkeypatch, table, *answers):
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    svc.supabase = table
    gem = _Gemini(*(answers or (_four("A rewritten paragraph, long enough to be kept."),)))
    monkeypatch.setattr(crypto, "get_gemini_client", lambda: gem)
    return svc, gem


async def _view(svc, **over):
    crypto._cache.clear()                       # five minutes later
    shown = await svc._build_snapshots(**{**ARGS, **over})
    await _drain(crypto)
    return shown


def _texts(shown):
    return [p for s in shown for p in s.paragraphs]


@pytest.mark.asyncio
async def test_an_old_text_is_shown_at_once_and_rewritten_for_the_next_reader(monkeypatch):
    table = _Table(_rows(40))
    svc, gem = _svc(monkeypatch, table)
    assert _texts(await _view(svc)) == [OLD] * 4, "never the template, never a wait"
    assert len(gem.calls) == 1
    assert len(table.upserts) == 1 and [r["category"] for r in table.upserts[0]] == list(_SECTIONS)
    assert len({r["generated_at"] for r in table.upserts[0]}) == 1, "one writing, one date"

    again = await _view(svc)
    assert "A rewritten paragraph, long enough to be kept." in _texts(again)
    assert any("Written in" in p for p in _texts(again))
    await _view(svc)
    assert len(gem.calls) == 1, "fresh for a month"


@pytest.mark.asyncio
@pytest.mark.parametrize("days, calls", [(0, 0), (29.9, 0), (30.1, 1), (4000, 1), (-2, 0)])
async def test_the_age_that_pays_for_a_rewrite(monkeypatch, days, calls):
    svc, gem = _svc(monkeypatch, _Table(_rows(days)))
    await _view(svc)
    assert len(gem.calls) == calls


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", [None, "", "yesterday", 5])
async def test_a_text_with_no_readable_date_is_due(monkeypatch, stamp):
    svc, gem = _svc(monkeypatch, _Table(_rows(generated_at=stamp)))
    assert _texts(await _view(svc)) == [OLD] * 4
    assert len(gem.calls) == 1


@pytest.mark.asyncio
async def test_the_oldest_of_the_four_decides(monkeypatch):
    rows = _rows(1)
    rows[2]["generated_at"] = (NOW - timedelta(days=90)).replace(tzinfo=None).isoformat()
    svc, gem = _svc(monkeypatch, _Table(rows))
    await _view(svc)
    assert len(gem.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    {"text": _four(), "finish_reason": "MAX_TOKENS"}, "===CATEGORY===Risks\nOne section only, the rest lost.",
    _four().replace("===CATEGORY===Next Big Moves", "===CATEGORY===Risks"),
    RuntimeError("down"),
], ids=["cut", "short", "repeated-heading", "outage"])
async def test_a_failed_rewrite_keeps_the_text_and_is_not_bought_again_at_once(monkeypatch, answer):
    table = _Table(_rows(40))
    svc, gem = _svc(monkeypatch, table, answer)
    for _ in range(4):
        assert _texts(await _view(svc)) == [OLD] * 4
    assert len(gem.calls) == 1 and table.upserts == []


@pytest.mark.asyncio
async def test_a_bad_rewrite_waits_a_day_and_an_outage_an_hour(monkeypatch):
    for answer, wait in (({"text": _four(), "finish_reason": "MAX_TOKENS"}, 24 * 3600),
                         (RuntimeError("down"), 3600)):
        crypto._ai_bad_answer_until.clear()
        svc, _gem = _svc(monkeypatch, _Table(_rows(40)), answer)
        before = crypto.time.monotonic()
        await _view(svc)
        assert wait <= crypto._ai_bad_answer_until["BTC"] - before < wait + 60


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [_rows(40), []], ids=["rewrite", "first-writing"])
async def test_a_text_that_could_not_be_stored_is_not_bought_again_every_five_minutes(monkeypatch, rows):
    svc, gem = _svc(monkeypatch, _Table(rows, write_error=RuntimeError("write refused")))
    before = crypto.time.monotonic()
    for _ in range(4):
        await _view(svc)
    assert len(gem.calls) == 1
    assert crypto._ai_bad_answer_until["BTC"] - before >= 24 * 3600, "it bought one every hour"


@pytest.mark.asyncio
async def test_sections_in_another_order_are_stored_in_screen_order(monkeypatch):
    body = "A rewritten paragraph, long enough to be kept."
    table = _Table(_rows(40))
    svc, _gem = _svc(monkeypatch, table, "".join(
        f"===CATEGORY==={c}\n{body}\n\n" for c in reversed(_SECTIONS)))
    await _view(svc)
    assert [r["category"] for r in table.upserts[0]] == list(_SECTIONS)


@pytest.mark.asyncio
async def test_a_table_that_cannot_be_read_starts_no_paid_run(monkeypatch, caplog):
    table = _Table(_rows(1), read_error=RuntimeError("connection reset"))
    svc, gem = _svc(monkeypatch, table)
    assert len(await _view(svc)) == 4 and gem.calls == []
    assert any("BTC" in r.getMessage() and "connection reset" in r.getMessage() for r in caplog.records)
    table.read_error = None
    assert _texts(await svc._build_snapshots(**ARGS)) == [OLD] * 4, "the outage was not cached"


@pytest.mark.asyncio
async def test_a_coin_the_lookup_could_not_name_keeps_its_text_unwritten(monkeypatch):
    svc, gem = _svc(monkeypatch, _Table(_rows(400)))
    assert _texts(await _view(svc, identified=False)) == [OLD] * 4
    assert gem.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("spoil", [
    lambda r: r[:3],
    lambda r: [{**r[0], "paragraphs": None}, *r[1:]],
    lambda r: [{**r[0], "paragraphs": "not a list"}, *r[1:]],
    lambda r: [{**r[0], "paragraphs": []}, *r[1:]],
    lambda r: [{**r[0], "paragraphs": [OLD, None]}, *r[1:]],
    lambda r: [{**r[0], "category": None}, *r[1:]],
], ids=["missing", "null", "text", "empty", "null-paragraph", "no-category"])
async def test_one_bad_row_is_written_anew_never_raised(monkeypatch, spoil):
    table = _Table(spoil(_rows(1)))
    svc, gem = _svc(monkeypatch, table)
    assert len(await _view(svc)) == 4
    assert len(gem.calls) == 1 and len(table.upserts) == 1


@pytest.mark.asyncio
async def test_a_stray_fifth_row_never_costs_a_call(monkeypatch):
    """Five rows read as "not four", so every view bought a new text."""
    svc, gem = _svc(monkeypatch, _Table([{**_rows(1)[0], "category": "Outlook"}, *_rows(1)[::-1]]))
    assert [s.category for s in await _view(svc)] == list(_SECTIONS)
    assert gem.calls == []


@pytest.mark.asyncio
async def test_readers_in_the_same_moment_share_one_rewrite(monkeypatch):
    import asyncio
    svc, gem = _svc(monkeypatch, _Table(_rows(40)))
    crypto._cache.clear()
    await asyncio.gather(*(svc._build_snapshots(**ARGS) for _ in range(8)))
    await _drain(crypto)
    assert len(gem.calls) == 1
