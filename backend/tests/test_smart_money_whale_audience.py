"""Whale / congress pushes reach the whale's FOLLOWERS only, each told about THEIR tickers.

C15 (2026-09-25, owner decision "Fix audience + copy") split one filing's readers into copy
variants by the subset of its tickers each reader holds — title, amount and route from that
subset (the dedup key is the whole filing's since 2026-12-19) — and gave a reader who holds none the whole filing in neutral copy.

2026-12-03 (owner: "for Whale, they should do alert or notification for the whale they
followed only"): the audience is the whale's followers (`_read_whale_followers`) and NO ONE ELSE. Holding a ticker in
the filing used to qualify a reader too (the union with `watchers_of_any`, now deleted); a
holder who does not follow the investor now gets nothing. The ACTIVE portfolio
(`_active_holdings`, read for the followers only) decides the wording alone: "in your
portfolio" over the follower's own tickers, else the whole filing.

No network: `fetch_all_rows` is patched for the whale read, and the dispatcher is a fake
that records every `notify_users` call. The fake still answers the OLD `watchers_of` /
`watchers_of_any`, so a revert to the union fails on an assertion, not a missing attribute.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.services import push_dispatch_service as pds
from app.services._whale_common import format_amount_range, parse_congress_amount_bounds
from app.services.notification_senders import smart_money_sender as sm
from app.services.push_dispatch_service import PushDispatchService
from app.utils.postgrest_paging import PAGE_SIZE

NOW = datetime(2026, 8, 12, 22, 0, tzinfo=timezone.utc)          # 18:00 ET run
_MEMBER = {"name": "Member A", "firm_name": None, "data_source": "congressional_house"}
_FUND = {"name": "Fund", "firm_name": "Fund B", "data_source": "13f"}


def _ptr(ticker, rng="$1,001 - $15,000", *, whale="w1", action="bought"):
    return {
        "id": str(uuid.uuid4()), "ticker": ticker, "company_name": ticker, "action": action,
        "amount": 0, "amount_range": rng, "date": "2026-07-28", "disclosure_date": "2026-08-10",
        "created_at": "2026-08-12T06:00:00+00:00", "whale_id": whale, "whales": dict(_MEMBER),
    }


def _13f(ticker, amount, *, whale="f1", when="2026-06-30"):
    return {
        "id": str(uuid.uuid4()), "ticker": ticker, "company_name": ticker, "action": "bought",
        "amount": amount, "amount_range": None, "date": when, "disclosure_date": None,
        "created_at": "2026-08-15T02:00:00+00:00", "whale_id": whale, "whales": dict(_FUND),
    }


class _Dispatcher:
    def __init__(self, watch=None, follows=None, cap_keep=None):
        self.watch = {u: list(ts) for u, ts in (watch or {}).items()}
        self.follows = follows or {}
        self.cap_keep = cap_keep
        self.calls, self.capped = [], []

    # the OLD selector, so a revert runs and fails on behaviour
    def watchers_of(self, ticker):
        return sorted(u for u, ts in self.watch.items() if ticker in ts)

    def watchers_of_any(self, tickers):
        wanted = [str(t).upper() for t in tickers]
        return {u: [t for t in wanted if t in ts] for u, ts in self.watch.items()
                if any(t in ts for t in wanted)}

    def followers_of_whale(self, whale_id):
        return list(self.follows.get(whale_id, []))

    # The whale phase reads the RAISING form (a failed read holds the cursor, below).
    def _read_whale_followers(self, whale_id):
        if whale_id in getattr(self, "follow_read_fails", ()):
            raise RuntimeError(f"whale_follows read failed for {whale_id}")
        return list(self.follows.get(whale_id, []))

    # `watch` now stands for each user's ACTIVE portfolio (2026-12-03): the whale phase reads
    # it only for the users it passes — its followers — and only to word the copy.
    def _active_holdings(self, users, tickers, *, what=""):
        self.holdings_asked = list(users)
        wanted = [str(t).upper() for t in tickers]
        return {u: [t for t in wanted if t in self.watch.get(u, [])] for u in users
                if any(t in self.watch.get(u, []) for t in wanted)}

    def _cap_after_preferences(self, users, kind, dedup_key, now):
        self.capped.append((list(users), kind.key, dedup_key))
        return sorted(users)[: self.cap_keep]

    async def notify_users(self, users, *, kind, title, body, dedup_key, route, **kw):
        self.calls.append({"users": list(users), "kind": kind, "title": title, "body": body,
                           "key": dedup_key, "route": dict(route)})
        return len(users)

    def seen_by(self, uid):
        got = [c for c in self.calls if uid in c["users"]]
        assert len(got) <= 1, f"{uid} got {len(got)} notifications for one filing"
        return got[0] if got else None


CURSOR = datetime(2026, 8, 11, tzinfo=timezone.utc)


async def _run(monkeypatch, rows, dispatcher, now=NOW):
    monkeypatch.setattr(sm, "fetch_all_rows", lambda *a, **k: list(rows))
    monkeypatch.setattr(sm, "get_supabase", lambda: SimpleNamespace(table=lambda name: None))
    monkeypatch.setattr(sm, "get_push_dispatch_service", lambda: dispatcher)
    return await sm._run_whale_phase(now=now, cursor=CURSOR)


TWELVE = [f"T{i:02d}" for i in range(1, 13)]


# ── audience: followers only ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_holder_who_does_not_follow_gets_nothing(monkeypatch):
    """The bug the owner found, pinned: holding T08 alone no longer makes a reader."""
    rows = [_ptr(t) for t in TWELVE]
    d = _Dispatcher(watch={"alice": ["T08"]})
    sent, _ = await _run(monkeypatch, rows, d)
    assert sent == 0 and d.calls == []
    assert d.seen_by("alice") is None


@pytest.mark.asyncio
async def test_a_follower_who_holds_the_eighth_ticker_is_told_about_it(monkeypatch):
    rows = [_ptr(t) for t in TWELVE]                                    # T08 is 8th read
    d = _Dispatcher(watch={"alice": ["T08"]}, follows={"w1": ["alice"]})
    await _run(monkeypatch, rows, d)
    got = d.seen_by("alice")
    assert got is not None, "a follower holding ticker #8 was never notified"
    assert "T08" in got["title"] and "T01" not in got["title"]
    assert got["route"]["ticker"] == "T08" and got["route"]["whale_id"] == "w1"
    assert got["key"] == sm.whale_dedup_key("w1", "bought", "2026-07-28", TWELVE)
    assert got["body"].endswith("in your portfolio.")
    assert d.holdings_asked == ["alice"], "the portfolio read is for the followers only"


@pytest.mark.asyncio
async def test_a_follower_who_holds_none_gets_neutral_copy_over_the_whole_filing(monkeypatch):
    rows = [_ptr(t) for t in TWELVE]
    d = _Dispatcher(follows={"w1": ["bob"]})
    await _run(monkeypatch, rows, d)
    got = d.seen_by("bob")
    assert got is not None
    assert "your portfolio" not in got["body"].lower()
    assert "watchlist" not in got["body"].lower()
    assert got["body"].startswith("New disclosed activity totalling ")
    assert "+9 more" in got["title"]
    total = format_amount_range(12 * 1001.0, 12 * 15000.0)
    assert total in got["body"]
    assert got["key"] == sm.whale_dedup_key("w1", "bought", "2026-07-28", TWELVE)
    for directive in ("follow", "copy", "consider", "you should"):
        assert directive not in got["body"].lower()


@pytest.mark.asyncio
async def test_a_follower_holding_one_of_three_is_told_that_tickers_amount_not_the_sum(monkeypatch):
    ranges = {"AAA": "$1,001 - $15,000", "BBB": "$15,001 - $50,000", "CCC": "$50,001 - $100,000"}
    rows = [_ptr(t, r) for t, r in ranges.items()]
    d = _Dispatcher(watch={"carol": ["BBB"]}, follows={"w1": ["carol"]})
    await _run(monkeypatch, rows, d)
    got = d.seen_by("carol")
    mine = format_amount_range(*parse_congress_amount_bounds(ranges["BBB"]))
    whole = format_amount_range(1001.0 + 15001.0 + 50001.0, 15000.0 + 50000.0 + 100000.0)
    assert f"totalling {mine} in your portfolio" in got["body"]
    assert whole not in got["body"]
    assert got["title"] == "Member A bought BBB"


@pytest.mark.asyncio
async def test_each_follower_gets_exactly_one_alert_and_holders_none(monkeypatch):
    rows = [_ptr(t) for t in ("AAA", "BBB", "CCC")]
    d = _Dispatcher(watch={"dan": ["CCC", "AAA"], "erin": ["AAA"]},
                    follows={"w1": ["dan", "frank"]})
    await _run(monkeypatch, rows, d)
    dan, erin, frank = d.seen_by("dan"), d.seen_by("erin"), d.seen_by("frank")
    assert dan["body"].endswith("in your portfolio.") and "BBB" not in dan["title"]
    assert dan["key"] == sm.whale_dedup_key("w1", "bought", "2026-07-28", ["AAA", "BBB", "CCC"])
    assert erin is None, "erin holds AAA but does not follow the member"
    assert "your portfolio" not in frank["body"]
    assert sorted(u for c in d.calls for u in c["users"]) == ["dan", "frank"]


@pytest.mark.asyncio
async def test_no_followers_means_no_portfolio_read_and_no_alert(monkeypatch):
    rows = [_ptr(t) for t in ("AAA", "BBB")]
    d = _Dispatcher(watch={"u1": ["AAA"]})
    await _run(monkeypatch, rows, d)
    assert d.calls == [] and not hasattr(d, "holdings_asked")


@pytest.mark.asyncio
async def test_a_failed_portfolio_read_gives_every_follower_the_whole_filing(monkeypatch, caplog):
    rows = [_ptr(t) for t in ("AAA", "BBB", "CCC")]
    d = _Dispatcher(watch={"dan": ["AAA"], "erin": ["AAA"]}, follows={"w1": ["dan"]})

    def _down(users, tickers, *, what=""):
        raise RuntimeError("520 from the edge")
    d._active_holdings = _down
    with caplog.at_level("WARNING"):
        await _run(monkeypatch, rows, d)
    assert sorted(u for c in d.calls for u in c["users"]) == ["dan"], "never a non-follower"
    assert "your portfolio" not in d.seen_by("dan")["body"]
    assert any("every follower gets the whole filing" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_an_open_ended_range_only_reaches_holders_of_that_ticker(monkeypatch):
    rows = [_ptr("BIG", "Over $50,000,000"), _ptr("SMALL", "$1,001 - $15,000")]
    d = _Dispatcher(watch={"gil": ["SMALL"], "hal": ["BIG"]}, follows={"w1": ["gil", "hal"]})
    await _run(monkeypatch, rows, d)
    assert "+" not in d.seen_by("gil")["body"].split("totalling ")[1]
    assert d.seen_by("hal")["body"].split("totalling ")[1].split(" ")[0].endswith("+")


@pytest.mark.asyncio
async def test_a_retry_of_the_same_data_derives_the_same_keys(monkeypatch):
    rows = [_ptr(t) for t in TWELVE]
    watch = {"a": ["T08"], "b": ["T02", "T11"], "c": ["T05"]}
    follows = {"w1": ["a", "b", "c", "z"]}
    first, second = _Dispatcher(watch=watch, follows=follows), \
        _Dispatcher(watch=watch, follows=follows)
    await _run(monkeypatch, rows, first)
    await _run(monkeypatch, list(reversed(rows)), second)       # different read order
    keys = lambda d: {u: c["key"] for c in d.calls for u in c["users"]}
    copy = lambda d: {u: (c["title"], c["body"], c["route"]["ticker"]) for c in d.calls for u in c["users"]}
    assert keys(first) == keys(second)
    assert copy(first) == copy(second), "the copy depended on the read order"


@pytest.mark.asyncio
async def test_a_deadline_day_13f_filing_reaches_its_follower(monkeypatch):
    """C13 end to end: Q2 (06-30) filed on its 08-14 deadline, read 08-15 at 18:00 ET."""
    rows = [_13f("NVDA", 4_000_000.0), _13f("AAPL", 9_000_000.0)]
    d = _Dispatcher(watch={"ivy": ["NVDA"]}, follows={"f1": ["ivy"]})
    sent, _ = await _run(monkeypatch, rows, d, now=datetime(2026, 8, 15, 22, 0, tzinfo=timezone.utc))
    got = d.seen_by("ivy")
    assert sent == 1 and got is not None and got["kind"] == "whale_13f"
    assert got["title"] == "Fund B bought NVDA" and "$4" in got["body"]


# ── the per-event scope cap ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_scope_cap_applies_to_the_whole_event_not_per_variant(monkeypatch):
    monkeypatch.setattr(sm, "MAX_RECIPIENTS_PER_SCOPE", 3)
    rows = [_ptr(t) for t in ("AAA", "BBB", "CCC")]
    d = _Dispatcher(watch={"u1": ["AAA"], "u2": ["BBB"], "u3": ["CCC"], "u4": ["AAA", "BBB"],
                           "x9": ["AAA"]},
                    follows={"w1": ["u1", "u2", "u3", "u4", "u5"]}, cap_keep=3)
    await _run(monkeypatch, rows, d)
    assert len(d.capped) == 1, "the event audience must be capped once, before the split"
    audience, kind, _key = d.capped[0]
    assert sorted(audience) == ["u1", "u2", "u3", "u4", "u5"] and kind == "congress_trade"
    notified = sorted(u for c in d.calls for u in c["users"])
    assert notified == ["u1", "u2", "u3"]


@pytest.mark.asyncio
async def test_an_audience_under_the_cap_is_not_pre_filtered(monkeypatch):
    rows = [_ptr(t) for t in ("AAA", "BBB")]
    d = _Dispatcher(watch={"u1": ["AAA"]}, follows={"w1": ["u1", "u2"]})
    await _run(monkeypatch, rows, d)
    assert d.capped == []
    assert sorted(u for c in d.calls for u in c["users"]) == ["u1", "u2"]


# ── the pure splitter ─────────────────────────────────────────────────────────


def test_variants_partition_the_followers_and_ignore_foreign_tickers():
    ranked = ["AAA", "BBB", "CCC"]
    held = {"x": ["ZZZ"], "y": ["bbb", "AAA"], "z": ["AAA", "BBB"], "": ["AAA"]}
    variants = sm._whale_audience_variants(ranked, held, ["x", "y", "z", "q", None, "q"])
    assert variants == [(("AAA", "BBB"), ["y", "z"]), ((), ["q", "x"])]


def test_a_holding_of_a_non_follower_is_never_placed():
    """A wider map passed in by mistake must not reach anyone who does not follow."""
    variants = sm._whale_audience_variants(["AAA"], {"stranger": ["AAA"], "f": ["AAA"]}, ["f"])
    assert variants == [(("AAA",), ["f"])]


def test_no_readers_means_no_variants():
    assert sm._whale_audience_variants(["AAA"], {}, []) == []
    assert sm._whale_audience_variants(["AAA"], {"u": ["AAA"]}, []) == []


def test_whale_copy_follower_form_keeps_the_informational_shape():
    title, body = sm.whale_copy("Fund B", "sold", ["AAA", "BBB", "CCC", "DDD"], "$2M",
                                in_portfolio=False)
    assert title == "Fund B sold AAA, BBB, CCC +1 more"
    assert body == "New disclosed activity totalling $2M."
    assert sm.whale_copy("Fund B", "sold", ["AAA"], "$2M")[1] == \
        "Disclosed activity totalling $2M in your portfolio."


# ── the broad selectors are gone ──────────────────────────────────────────────


def test_the_master_watchlist_selectors_are_deleted_and_the_phase_never_names_them():
    """A leftover broad selector gets wired back in (the `asset_type_of` precedent)."""
    assert not hasattr(PushDispatchService, "watchers_of")
    assert not hasattr(PushDispatchService, "watchers_of_any")
    src = "\n".join(l for l in inspect.getsource(sm._run_whale_phase).splitlines()
                    if not l.strip().startswith("#"))
    assert "_read_whale_followers" in src and "_active_holdings" in src
    assert "watchers_of" not in src
    assert pds.MAX_AUDIENCE_SCAN_PAGES >= 10


# ── a failed follower read never loses the filing ───────────────────────────


def _created(rows, stamp):
    return [dict(r, created_at=stamp) for r in rows]


@pytest.mark.asyncio
async def test_a_failed_follower_read_holds_the_cursor_under_that_filing(monkeypatch, caplog):
    """Followers are the WHOLE audience: "nobody" on a blip, with the cursor moved past the
    rows, lost the filing for every follower for good (review 2026-12-03)."""
    old = _created([_13f("AAA", 5e6, whale="f1")], "2026-08-15T01:00:00+00:00")
    new = _created([_13f("BBB", 9e6, whale="f2")], "2026-08-15T03:00:00+00:00")
    d = _Dispatcher(follows={"f1": ["alice"], "f2": ["bob"]})
    d.follow_read_fails = {"f1"}
    with caplog.at_level("ERROR", logger=sm.logger.name):
        sent, cursor = await _run(monkeypatch, old + new, d)
    assert d.seen_by("alice") is None and d.seen_by("bob") is not None
    assert sent == 1
    # Just under f1's row: the next run's `gt` read sees it again; f2 is re-read too and
    # its claim absorbs the repeat.
    assert cursor == datetime(2026, 8, 15, 0, 59, 59, 999999, tzinfo=timezone.utc)
    assert any("follower read failed" in r.getMessage() and "f1" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_without_a_failure_the_cursor_moves_past_every_row(monkeypatch):
    old = _created([_13f("AAA", 5e6, whale="f1")], "2026-08-15T01:00:00+00:00")
    new = _created([_13f("BBB", 9e6, whale="f2")], "2026-08-15T03:00:00+00:00")
    d = _Dispatcher(follows={"f1": ["alice"], "f2": ["bob"]})
    _, cursor = await _run(monkeypatch, old + new, d)
    assert cursor == datetime(2026, 8, 15, 3, 0, tzinfo=timezone.utc)


def test_the_held_cursor_never_goes_below_the_run_cursor_or_guesses_a_stamp():
    since = datetime(2026, 8, 15, 1, 0, tzinfo=timezone.utc)
    assert sm._cursor_below([{"created_at": "2026-08-15T01:00:00+00:00"}], since) == since
    assert sm._cursor_below([{"created_at": "garbage"}, {}], since) == since
    assert sm._cursor_below([{"created_at": "2026-08-15T02:00:00"},          # naive = UTC
                             {"created_at": "2026-08-15T05:00:00Z"}], since) == \
        datetime(2026, 8, 15, 1, 59, 59, 999999, tzinfo=timezone.utc)


def test_the_in_portfolio_body_is_reworded_without_the_claim_and_nothing_else():
    held = sm.whale_copy("Fund B", "bought", ["AAA"], "$1K–$15K")[1]
    plain = sm.whale_copy("Fund B", "bought", ["AAA"], "$1K–$15K", in_portfolio=False)[1]
    assert sm.whale_body_without_portfolio(held) == plain
    for other in (plain, "", None, 3, "Disclosed activity totalling  in your portfolio.",
                  "Something else in your portfolio."):
        assert sm.whale_body_without_portfolio(other) is None


# ── the event budget (2026-12-19) ───────────────────────────────────────────


def _deadline_night(n):
    """`n` followed funds, each a $100M+ filing, and one small congressional filing written
    in the MIDDLE of them."""
    rows = [dict(_13f(f"F{i}", 1e8 + i, whale=f"f{i}"),
                 created_at=f"2026-08-12T01:{i:02d}:00+00:00") for i in range(n)]
    return rows + [dict(_ptr("NVDA", "$1,001 - $15,000"), created_at="2026-08-12T01:20:30+00:00")]


@pytest.mark.asyncio
async def test_a_13f_wave_never_spends_the_congress_budget(monkeypatch):
    rows = _deadline_night(45)
    d = _Dispatcher(follows={"w1": ["alice"], **{f"f{i}": ["bob"] for i in range(45)}})
    await _run(monkeypatch, rows, d)
    assert d.seen_by("alice") is not None


@pytest.mark.asyncio
async def test_unfollowed_filings_spend_no_budget_and_do_not_hold_the_cursor(monkeypatch, caplog):
    monkeypatch.setattr(sm, "MAX_EVENTS_PER_PHASE", 1)
    d = _Dispatcher(follows={"f0": ["bob"]})                     # the smallest of 45
    with caplog.at_level("WARNING", logger=sm.logger.name):
        sent, cursor = await _run(monkeypatch, _deadline_night(45), d)
    assert sent == 1 and d.seen_by("bob") is not None
    assert cursor == datetime(2026, 8, 12, 1, 44, tzinfo=timezone.utc)
    assert not [r for r in caplog.records if "budget" in r.getMessage()]


class _Ledger(_Dispatcher):
    """Remembers claims across runs, as `notification_events` does."""

    async def notify_users(self, users, **kw):
        seen = self.__dict__.setdefault("claimed", set())
        fresh = [u for u in users if (u, kw["dedup_key"]) not in seen]
        seen.update((u, kw["dedup_key"]) for u in fresh)
        kw["outcomes"].update({u: "sent" if u in fresh else "duplicate" for u in users})
        return await super().notify_users(fresh, **kw) if fresh else 0


@pytest.mark.asyncio
async def test_cut_filings_are_logged_held_and_sent_by_the_next_run(monkeypatch, caplog):
    """The held cursor must make PROGRESS: the same top filings win again next run, and if
    they spent the budget again the cut ones would never be reached."""
    monkeypatch.setattr(sm, "MAX_EVENTS_PER_PHASE", 2)
    rows = _deadline_night(5)[:5]
    d = _Ledger(follows={f"f{i}": [f"u{i}"] for i in range(5)})
    with caplog.at_level("WARNING", logger=sm.logger.name):
        sent, cursor = await _run(monkeypatch, rows, d)
    assert sent == 2 and d.seen_by("u4") and d.seen_by("u3")
    assert cursor == datetime(2026, 8, 12, 0, 59, 59, 999999, tzinfo=timezone.utc)
    assert any("3 followed filing(s) not sent" in r.getMessage() for r in caplog.records)
    assert (await _run(monkeypatch, rows, d))[0] == 2
    sent, cursor = await _run(monkeypatch, rows, d)
    assert sent == 1 and all(d.seen_by(f"u{i}") for i in range(5))
    assert cursor == datetime(2026, 8, 12, 1, 4, tzinfo=timezone.utc)


@pytest.mark.asyncio
@pytest.mark.parametrize("before,after", [
    ([], ["AAA"]), (["AAA"], []), (["AAA"], ["AAA", "BBB"]), (None, ["AAA"]),   # None = failed read
])
async def test_a_re_read_filing_is_not_sent_again_after_a_portfolio_change(
        monkeypatch, before, after):
    d = _Ledger(watch={"bob": before or []}, follows={"w1": ["bob"]})
    read = d._active_holdings
    if before is None:
        def _down(users, tickers, *, what=""):
            raise RuntimeError("520 from the edge")
        d._active_holdings = _down
    rows = [_ptr("AAA"), _ptr("BBB")]
    assert (await _run(monkeypatch, rows, d))[0] == 1
    d._active_holdings, d.watch = read, {"bob": after}
    assert (await _run(monkeypatch, rows, d))[0] == 0
    assert d.seen_by("bob") is not None
    # A second filing on the same trade date is still news.
    assert (await _run(monkeypatch, [_ptr("CCC")], d))[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,held", [
    ("claim_failed", True), ("error", True),
    ("sent", False), ("duplicate", False), ("preference_off", False), ("cap_reached", False),
])
async def test_only_a_failed_claim_holds_the_cursor(monkeypatch, outcome, held):
    rows = _created([_13f("AAA", 5e6, whale="f1")], "2026-08-12T01:00:00+00:00")
    d = _Dispatcher(follows={"f1": ["alice"]})

    async def _notify(users, *, outcomes, **kw):
        outcomes.update({u: outcome for u in users})
        return 0
    d.notify_users = _notify
    _, cursor = await _run(monkeypatch, rows, d)
    at = datetime(2026, 8, 12, 1, 0, tzinfo=timezone.utc)
    assert (cursor < at) if held else (cursor == at)


# ── an amount nobody can read is never "$0" ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("rng", [
    "undisclosed", "None", "nan - nan", "Over", "See attachment",
])
async def test_an_unreadable_bucket_leaves_the_amount_out(monkeypatch, rng):
    d = _Dispatcher(watch={"alice": ["AAA"]}, follows={"w1": ["alice", "bob"]})
    await _run(monkeypatch, [_ptr("AAA", rng)], d)
    assert d.seen_by("alice")["body"] == "Newly disclosed activity in your portfolio."
    assert d.seen_by("bob")["body"] == "New disclosed activity."


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0, None, float("nan"), "n/a"])
async def test_a_13f_row_with_no_amount_never_reads_zero_dollars(monkeypatch, amount):
    d = _Dispatcher(follows={"f1": ["bob"]})
    await _run(monkeypatch, [_13f("AAA", amount)], d)
    assert d.seen_by("bob")["body"] == "New disclosed activity."


@pytest.mark.asyncio
async def test_a_partly_unreadable_total_is_a_floor_and_only_for_those_tickers(monkeypatch):
    rows = [_ptr("AAA", "$15,001 - $50,000"), _ptr("BBB", "undisclosed")]
    d = _Dispatcher(watch={"alice": ["AAA"]}, follows={"w1": ["alice", "bob"]})
    await _run(monkeypatch, rows, d)
    assert d.seen_by("bob")["body"] == "New disclosed activity totalling $15K+."
    assert "totalling $15K – $50K in" in d.seen_by("alice")["body"]


@pytest.mark.asyncio
async def test_a_13f_with_one_unknown_amount_is_a_floor(monkeypatch):
    d = _Dispatcher(follows={"f1": ["bob"]})
    await _run(monkeypatch, [_13f("AAA", 5e6), _13f("BBB", None)], d)
    assert d.seen_by("bob")["body"] == "New disclosed activity totalling $5.0M+."


def test_the_no_amount_body_loses_the_portfolio_claim_at_the_wake_too():
    held = sm.whale_copy("Fund B", "bought", ["AAA"], None)[1]
    assert sm.whale_body_without_portfolio(held) == \
        sm.whale_copy("Fund B", "bought", ["AAA"], None, in_portfolio=False)[1]
    assert "portfolio" not in sm.whale_body_without_portfolio(held)


# ── stored rows that are not news (Whales deep check, 2026-12-19) ────────────


def _filed(row, *, group="g1", count=1, grouped="2026-08-12T05:59:59+00:00"):
    return {**row, "trade_group_id": group,
            "whale_trade_groups": {"trade_count": count, "created_at": grouped}}


async def _run_with_history(monkeypatch, rows, history, dispatcher):
    """`fetch_all_rows` answers the run's read and the earlier-rows read separately."""
    asked = []

    def _read(build, *, what, **kw):
        asked.append(what)
        if "earlier" not in what:
            return list(rows)
        if isinstance(history, Exception):
            raise history
        return list(history)

    monkeypatch.setattr(sm, "fetch_all_rows", _read)
    monkeypatch.setattr(sm, "get_supabase", lambda: SimpleNamespace(table=lambda name: None))
    monkeypatch.setattr(sm, "get_push_dispatch_service", lambda: dispatcher)
    sent, cursor = await sm._run_whale_phase(now=NOW, cursor=CURSOR)
    return sent, cursor, asked


@pytest.mark.asyncio
async def test_a_row_added_to_an_old_filing_is_not_pushed_and_the_cursor_passes_it(monkeypatch):
    rows = [_filed(_ptr("CEG"), grouped="2026-07-20T06:00:00+00:00"),
            _filed(_13f("AQR", 5e6), group="g2", grouped="2026-07-20T06:00:00+00:00")]
    d = _Dispatcher(follows={"w1": ["bob"], "f1": ["bob"]})
    sent, cursor, _ = await _run_with_history(monkeypatch, rows, [], d)
    assert sent == 0 and d.calls == []
    assert cursor == datetime(2026, 8, 15, 2, tzinfo=timezone.utc), "the rows would be re-read forever"


@pytest.mark.asyncio
async def test_only_the_late_row_is_left_out_of_a_mixed_run(monkeypatch):
    rows = [_filed(_ptr("OLD"), group="g0", grouped="2026-07-20T06:00:00+00:00"),
            _filed(_ptr("NEW")), _ptr("NOEMBED"),
            {**_filed(_ptr("BADSTAMP")), "created_at": "not a date"}]
    d = _Dispatcher(follows={"w1": ["bob"]})
    await _run_with_history(monkeypatch, rows, [], d)
    title = d.seen_by("bob")["title"]
    assert "OLD" not in title
    assert all(t in title for t in ("NEW", "NOEMBED", "BADSTAMP")), "an unjudgeable row was lost"


@pytest.mark.asyncio
async def test_a_filing_fmp_re_dated_by_a_day_is_not_pushed_twice(monkeypatch):
    first = {**_ptr("CVX"), "date": "2026-07-27", "disclosure_date": "2026-08-09",
             "created_at": "2026-08-10T06:00:00+00:00"}
    d = _Dispatcher(follows={"w1": ["bob"]})
    sent, _, asked = await _run_with_history(monkeypatch, [_ptr("CVX")], [first], d)
    assert sent == 0 and d.calls == []
    assert any("earlier" in w for w in asked)


@pytest.mark.asyncio
async def test_two_real_lots_against_one_earlier_row_still_tell_the_second(monkeypatch):
    first = {**_ptr("CVX"), "date": "2026-07-27", "created_at": "2026-08-10T06:00:00+00:00"}
    rows = [_ptr("CVX"), {**_ptr("CVX"), "date": "2026-07-26"}]
    d = _Dispatcher(follows={"w1": ["bob"]})
    await _run_with_history(monkeypatch, rows, [first], d)
    assert "CVX" in d.seen_by("bob")["title"]


@pytest.mark.asyncio
async def test_a_failed_history_read_sends_the_filing(monkeypatch, caplog):
    d = _Dispatcher(follows={"w1": ["bob"]})
    with caplog.at_level("WARNING"):
        sent, _, _ = await _run_with_history(
            monkeypatch, [_ptr("CVX")], RuntimeError("supabase down"), d)
    assert sent == 1 and "earlier congressional rows read failed" in caplog.text


@pytest.mark.asyncio
async def test_a_twin_read_in_the_same_run_keeps_the_filing_key_stable(monkeypatch):
    """A held cursor re-reads the original beside its re-dated copy: the key must not move."""
    original = {**_ptr("CVX"), "created_at": "2026-08-11T06:00:00+00:00"}
    copy = {**_ptr("CVX"), "date": "2026-07-29"}
    d = _Dispatcher(follows={"w1": ["bob"]})
    await _run_with_history(monkeypatch, [original, copy], [], d)
    assert d.seen_by("bob")["key"] == sm.whale_dedup_key("w1", "bought", "2026-07-28", ["CVX"])


@pytest.mark.asyncio
@pytest.mark.parametrize("count, cut", [(3660, True), (5, True), (4, False), (None, False),
                                        ("n/a", False), (float("nan"), False)])
async def test_a_cut_13f_never_states_its_stored_rows_as_the_whole_filing(monkeypatch, count, cut):
    rows = [_filed(_13f(t, 1e6 * n), count=count, grouped="2026-08-15T01:59:59+00:00")
            for n, t in enumerate(("AAA", "BBB", "CCC", "DDD"), 1)]
    d = _Dispatcher(watch={"amy": ["AAA"]}, follows={"f1": ["amy", "bob"]})
    await _run_with_history(monkeypatch, rows, [], d)
    bob, amy = d.seen_by("bob"), d.seen_by("amy")
    assert ("more" in bob["title"]) is (not cut)
    assert bob["body"].startswith("Largest disclosed moves total " if cut else "New disclosed activity")
    # The quiet-hours wake parses this one back: unchanged either way.
    assert sm.whale_body_without_portfolio(amy["body"])


@pytest.mark.asyncio
async def test_a_sold_side_counts_the_bought_rows_of_its_filing_too(monkeypatch):
    rows = [_filed(_13f("AAA", 1e6), count=2, grouped="2026-08-15T01:59:59+00:00"),
            _filed({**_13f("BBB", 2e6), "action": "sold"}, count=2,
                   grouped="2026-08-15T01:59:59+00:00")]
    d = _Dispatcher(follows={"f1": ["bob"]})
    await _run_with_history(monkeypatch, rows, [], d)
    assert len(d.calls) == 2 and all("Largest" not in c["body"] for c in d.calls)


@pytest.mark.asyncio
async def test_a_congress_filing_is_never_called_its_largest_moves(monkeypatch):
    d = _Dispatcher(follows={"w1": ["bob"]})
    await _run_with_history(monkeypatch, [_filed(_ptr("AAA"), count=9)], [], d)
    assert "Largest" not in d.seen_by("bob")["body"]


def test_the_whale_read_embeds_what_the_late_row_guard_needs():
    src = inspect.getsource(sm._run_whale_phase)
    assert '"trade_group_id, whale_trade_groups(trade_count, created_at)"' in src


@pytest.mark.asyncio
@pytest.mark.parametrize("disclosed, told", [("2026-07-29", True), ("2026-07-28", False)])
async def test_a_disclosure_older_than_fourteen_days_is_history_not_news(monkeypatch, disclosed, told):
    """The sweep can store a whole NEW group for an old filing, which the late-row guard,
    judging a row against its own group, cannot see."""
    d = _Dispatcher(follows={"w1": ["bob"]})
    await _run_with_history(
        monkeypatch, [_filed({**_ptr("CVX"), "disclosure_date": disclosed})], [], d)
    assert bool(d.calls) is told
