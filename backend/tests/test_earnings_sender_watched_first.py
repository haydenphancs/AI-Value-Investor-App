"""The earnings pass must cap WATCHED symbols, not the market-wide calendar.

`get_earnings_calendar` returns every company reporting in a three-day window — hundreds on
a heavy day. The pass sliced that to `MAX_SYMBOLS_PER_PASS` BEFORE asking who was watching,
so whether a user heard about their own holding came down to where FMP happened to place it
in the response — and `run.success = True` then stamped the day complete, so nothing
retried it (found 2026-09-12).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

import app.services.notification_senders.earnings_sender as es
from app.config import settings


def test_only_watched_rows_survive_the_filter():
    rows = [("AAPL", "2026-09-13", "bmo"), ("ZZZZ", "2026-09-13", "amc"),
            ("msft", "2026-09-13", "bmo")]
    assert es._only_watched(rows, {"AAPL", "MSFT"}) == [rows[0], rows[2]], \
        "the filter must be case-insensitive and preserve the selector's order"
    assert es._only_watched(rows, set()) == []
    assert es._only_watched([], {"AAPL"}) == []


def test_a_read_failure_fails_the_pass_so_the_day_is_retried(monkeypatch):
    """An unreadable watchlist is not evidence that a symbol is unwatched — AND it must
    not look like a successful run of zero.

    Returning an empty set here notified nobody (correct) but let the caller fall through
    to `run.success = True`, which stamps `run_day` and stops every later hourly wake from
    retrying. One transient 520 therefore cost every user their whole day of earnings
    notifications. Raising is what `run_earnings_notifications`'s own docstring calls the
    retry mechanism.
    """
    class _SB:
        def rpc(self, *a, **k):
            raise RuntimeError("permission denied")

    monkeypatch.setattr("app.database.get_supabase", lambda: _SB())
    with pytest.raises(RuntimeError):
        es._watched_tickers()


@pytest.mark.asyncio
async def test_a_watched_read_failure_does_not_stamp_the_day_complete(monkeypatch):
    """End-to-end: the pass must leave `run.success` False so `finish()` does not stamp
    `run_day`, and it must dispatch nothing."""
    import contextlib
    import app.services.notification_senders.earnings_sender as mod

    class _Run:
        def __init__(self):
            self.success = False
            self.notified = 0
            self.cursor = None
            self.error = None

    run = _Run()

    @contextlib.asynccontextmanager
    async def _claim(_job):
        yield run

    class _FMP:
        async def get_earnings_calendar(self, **kw):
            # A heavy reporting day — the pass has real work it is about to lose. Dated
            # from the run's own ET day: the calendar is read one day per call and each
            # row is kept only under its own date.
            today = es._et_today()
            return [
                {"symbol": "AAPL", "date": (today + timedelta(days=1)).isoformat(),
                 "epsActual": None},
                {"symbol": "NVDA", "date": today.isoformat(), "epsActual": 1.2,
                 "epsEstimated": 1.0},
            ]

    dispatched = []

    async def _no_dispatch(**kw):
        dispatched.append(kw)
        return 1

    monkeypatch.setattr(mod, "claimed_job", _claim)
    monkeypatch.setattr(mod, "get_fmp_client", lambda: _FMP())
    monkeypatch.setattr(mod, "_dispatch", _no_dispatch)
    # These rows must not reach the live records, a singleton shared with every later test.
    monkeypatch.setattr(settings, "EARNINGS_LIVE_ENABLED", False)

    class _SB:
        def rpc(self, *a, **k):
            raise RuntimeError("520 from the edge")

    monkeypatch.setattr("app.database.get_supabase", lambda: _SB())

    with pytest.raises(RuntimeError):
        await mod.run_earnings_notifications()

    assert run.success is False, (
        "a failed watched-ticker read stamped the ET day COMPLETE — every later wake "
        "that day returns at `if run is None` and nobody is ever notified"
    )
    assert dispatched == [], "nothing may be sent when the watched set is unknown"


def test_the_watched_set_is_upper_cased(monkeypatch):
    class _SB:
        def rpc(self, name, params):
            assert name == "get_top_watchlist_tickers"
            return type("E", (), {"execute": lambda _s: type("R", (), {
                "data": [{"ticker": "aapl"}, {"ticker": "MSFT"}, {"ticker": None}]})()})()

    monkeypatch.setattr("app.database.get_supabase", lambda: _SB())
    assert es._watched_tickers() == {"AAPL", "MSFT"}


def test_the_cap_is_applied_after_the_filter_not_before():
    """The ordering that is the whole bug: with 500 companies reporting and 2 watched,
    both watched ones must be notified."""
    import ast
    import inspect
    import re

    src = inspect.getsource(es)
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and "run_earnings" in n.name)
    body = ast.get_source_segment(src, fn)
    code = "\n".join(re.sub(r"#.*$", "", l) for l in body.splitlines())
    filt = code.index("_only_watched(select_upcoming")
    cap = code.index("[:MAX_SYMBOLS_PER_PASS]")
    assert filt < cap, (
        "the market-wide calendar is still truncated before anyone checks who is watching"
    )
    assert "select_upcoming(rows, today)[:MAX_SYMBOLS_PER_PASS]" not in code


def test_a_truncated_watched_set_is_announced():
    """Brace-bounded and comment-stripped, per `.claude/rules/testing.md` §3.

    This read `"per-pass cap is" in src and "logger.warning" in src` over the WHOLE
    module. `logger.warning` appears independently in `_watched_tickers`, so that half was
    satisfied unconditionally, and the other half is a substring a COMMENT next to the fix
    satisfies just as well — the canonical vacuity this repo keeps getting bitten by.
    Replacing the call with `pass  # the per-pass cap is applied here` kept it green.
    """
    import ast
    import inspect
    import re

    src = inspect.getsource(es)
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and n.name == "run_earnings_notifications")
    body = ast.get_source_segment(src, fn)
    assert body, "could not isolate run_earnings_notifications"
    code = "\n".join(re.sub(r"#.*$", "", line) for line in body.splitlines())

    # The announcement must be a real WARNING CALL inside this function, guarded on the
    # cap actually having bitten — not a string that happens to live in the file.
    warns = [
        n for n in ast.walk(ast.parse(ast.get_source_segment(src, fn)))
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute) and n.func.attr == "warning"
    ]
    texts = [
        a.value for w in warns for a in w.args
        if isinstance(a, ast.Constant) and isinstance(a.value, str)
    ]
    assert any("per-pass cap" in t for t in texts), (
        "the truncation is not announced by a logger.warning INSIDE "
        "run_earnings_notifications — silently dropping watched companies is how this "
        "went unnoticed"
    )
    assert "MAX_SYMBOLS_PER_PASS" in code


def test_the_watched_lookup_limit_does_not_claim_a_bound_it_does_not_have():
    """PostgREST clamps this project's responses to ~1,000 rows whatever the client asks
    for — RPC results included. A constant above that describes a bound that does not
    exist, and the previous value (5000) was commented as "far above any plausible
    watchlist breadth, so the filter itself never becomes the truncation", which was
    exactly backwards: the truncation was already happening at 1,000.
    """
    assert es._WATCHED_LOOKUP_LIMIT <= 1000, (
        f"_WATCHED_LOOKUP_LIMIT is {es._WATCHED_LOOKUP_LIMIT}, above PostgREST's ~1000-row "
        "server cap — the constant promises a reach the read does not have"
    )



# ── F17-8: hitting the clamp is LOUD ─────────────────────────────────────────


def _rpc_with_rows(monkeypatch, n: int):
    class _Res:
        data = [{"ticker": f"T{i}"} for i in range(n)]

    class _Q:
        def execute(self):
            return _Res()

    class _SB:
        def rpc(self, name, params):
            assert params == {"n": es._WATCHED_LOOKUP_LIMIT}
            return _Q()

    monkeypatch.setattr("app.database.get_supabase", lambda: _SB())


def test_a_clamped_watched_read_warns_that_watchers_will_be_skipped(monkeypatch, caplog):
    _rpc_with_rows(monkeypatch, es._WATCHED_LOOKUP_LIMIT)
    with caplog.at_level("WARNING"):
        out = es._watched_tickers()
    assert len(out) == es._WATCHED_LOOKUP_LIMIT
    hits = [r for r in caplog.records if "clamp" in r.getMessage() and "skipped" in r.getMessage()]
    assert hits, "a full page is the clamp — the skip must be visible in the log"


def test_a_short_watched_read_is_silent(monkeypatch, caplog):
    _rpc_with_rows(monkeypatch, es._WATCHED_LOOKUP_LIMIT - 1)
    with caplog.at_level("WARNING"):
        es._watched_tickers()
    assert not [r for r in caplog.records if "clamp" in r.getMessage()]


def test_a_clamped_ranked_read_warns_for_the_live_loop(monkeypatch, caplog):
    _rpc_with_rows(monkeypatch, es._WATCHED_LOOKUP_LIMIT)
    with caplog.at_level("WARNING"):
        out = es._watched_tickers_ranked()
    assert len(out) == es._WATCHED_LOOKUP_LIMIT
    hits = [r for r in caplog.records
            if "clamp" in r.getMessage() and "earnings-live" in r.getMessage()]
    assert len(hits) == 1
    assert "no live push" in hits[0].getMessage()


def test_a_short_ranked_read_is_silent(monkeypatch, caplog):
    _rpc_with_rows(monkeypatch, es._WATCHED_LOOKUP_LIMIT - 1)
    with caplog.at_level("WARNING"):
        es._watched_tickers_ranked()
    assert not [r for r in caplog.records if "clamp" in r.getMessage()]


def test_the_ranked_clamp_counts_the_raw_rows_not_the_cleaned_list(monkeypatch, caplog):
    """A full page is the clamp, however many of its rows the cleaning then drops."""
    rows = [{"ticker": "AAPL"} for _ in range(es._WATCHED_LOOKUP_LIMIT)]

    class _Res:
        data = rows

    class _Q:
        def execute(self):
            return _Res()

    class _SB:
        def rpc(self, name, params):
            return _Q()

    monkeypatch.setattr("app.database.get_supabase", lambda: _SB())
    with caplog.at_level("WARNING"):
        assert es._watched_tickers_ranked() == ["AAPL"]
    assert [r for r in caplog.records if "clamp" in r.getMessage()]


def test_both_selectors_read_the_watched_rows_only():
    """An unwatched company's malformed row must not be able to stop the pass."""
    import inspect
    import re

    code = re.sub(r"#.*", "", inspect.getsource(es.run_earnings_notifications))
    assert "select_upcoming(watched_rows, today)" in code
    assert "select_results(watched_rows, today" in code
    assert "watched_rows = [row for row in rows if _symbol(row) in watched]" in code
