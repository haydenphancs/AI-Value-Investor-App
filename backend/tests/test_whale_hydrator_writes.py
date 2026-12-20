"""The sweep's write path after the 2026-12-19 review: off the event loop, one writer per
whale, honest alerts, and an outage that is not recorded as a finished day."""
from __future__ import annotations

import asyncio
import threading

import pytest

import scripts.hydrate_whales as hw
from app.services import whale_service as ws
from app.services._whale_common import RETURN_UNAVAILABLE, AnnualReturn
from app.services._whale_congress import StoredFiling, build_congress_book

TODAY = "2026-12-19"


# ── Outage gate ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("stats,outage", [
    ({"roster": 56, "upstream_failed": 56}, True),
    ({"roster": 56, "errors": 6, "upstream_failed": 6}, True),
    ({"roster": 56, "upstream_failed": 1, "processed": 0, "skipped": 55}, False),
    ({"roster": 5, "errors": 1}, False),                    # exactly 20%
    ({"roster": 56, "skipped": 56, "processed": 0}, False),  # nothing changed = a success
    ({"roster": 0, "errors": 3}, False), ({}, False), ({"roster": None}, False),
])
def test_only_a_broad_failure_is_an_outage(stats, outage):
    assert (hw.sweep_outage(stats) is not None) is outage


# ── Alerts ───────────────────────────────────────────────────────────────────


class _SB:
    def __init__(self):
        self.ops = []

    def table(self, name):
        return _Q(self, name)


class _Q:
    def __init__(self, sb, name):
        self.sb, self.name, self.verb, self.rows = sb, name, "select", None

    def __getattr__(self, verb):
        def call(*a, **_k):
            if verb in ("insert", "upsert", "update", "delete"):
                self.verb, self.rows = verb, (a[0] if a else None)
            return self
        return call

    def execute(self):
        self.sb.ops.append((self.name, self.verb, self.rows))
        data = []
        if self.name == "whale_trade_groups" and self.verb == "upsert":
            data = [{"id": f"g-{r['date']}", "date": r["date"]} for r in self.rows]
        return type("R", (), {"data": data})()


def _hydrator(sb=None):
    h = object.__new__(hw.WhaleHydrator)
    h.sb = sb or _SB()
    return h


def _alert(group, **snap):
    h = _hydrator()
    h._maybe_generate_alert("w", {"trade_group": group, **snap})
    return next((r["description"] for n, v, r in h.sb.ops
                 if (n, v) == ("whale_alerts", "insert")), None)


def _tr(ticker, action, amount, kind="Increased", rng=None):
    return {"ticker": ticker, "action": action, "amount": amount, "trade_type": kind,
            "amount_range": rng}


def test_the_alert_names_the_lead_trade_in_the_net_direction_with_its_own_amount():
    text = _alert({"net_action": "SOLD", "net_amount": 1e9, "trade_count": 3, "trades": [
        _tr("NVDA", "BOUGHT", 3e9), _tr("AAPL", "SOLD", 2.5e9), _tr("KO", "SOLD", 1.5e9)]})
    assert text == "Disclosed selling $2.50B of AAPL"


def test_new_positions_sum_only_the_new_rows_and_count_the_uncut_filing():
    trades = [_tr(f"N{i}", "BOUGHT", 1e8, "New") for i in range(5)] + [_tr("OLD", "BOUGHT", 9e9)]
    assert _alert({"net_action": "BOUGHT", "net_amount": 9.5e9, "trade_count": 6, "trades": trades}) \
        == "Disclosed 5 new positions worth $500.0M in total"
    assert _alert({"net_action": "BOUGHT", "net_amount": 9.5e9, "trade_count": 80, "trades": trades,
                   "new_count": 61, "new_total": 7e9}) == "Disclosed 61 new positions worth $7.00B in total"


def test_a_politicians_alert_never_shows_a_midpoint():
    text = _alert({"net_action": "BOUGHT", "net_amount": 3e6, "trade_count": 3, "trades": [
        _tr("MSFT", "BOUGHT", 3_000_000.5, rng="$1,000,001 - $5,000,000"),
        _tr("KO", "BOUGHT", 8000.5, rng="$1,001 - $15,000")]})
    assert text == "Disclosed buying $1.0M – $5.0M of MSFT" and "3" not in text


def test_a_politicians_small_purchases_are_not_a_large_move_and_options_say_so():
    small = [_tr(f"N{i}", "BOUGHT", 8000.5, "New", rng="$1,001 - $15,000") for i in range(5)]
    assert _alert({"net_action": "BOUGHT", "net_amount": 40_002.5, "trade_count": 5, "trades": small}) is None
    lead = {**_tr("NVDA", "BOUGHT", 3_000_000.5, rng="$1,000,001 - $5,000,000"),
            "company_name": "NVIDIA Corp · Options"}
    assert _alert({"net_action": "BOUGHT", "net_amount": 3e6, "trade_count": 6, "trades": [lead, *small]}) \
        == "Disclosed buying $1.0M – $5.0M of NVDA (Options)"


@pytest.mark.parametrize("group", [
    None, {}, {"trades": None, "net_amount": None, "trade_count": None},
    {"trades": [], "net_amount": 1e9, "trade_count": 4, "net_action": "BOUGHT"},
    {"trades": [None, "x"], "net_amount": float("nan"), "trade_count": 9},
])
def test_a_group_with_nothing_to_name_posts_no_alert(group):
    assert _alert(group) is None


# ── A politician's persist ───────────────────────────────────────────────────


def _row(sym="AAPL", disc="2026-12-15", amount="$1,000,001 - $5,000,000"):
    return {"symbol": sym, "type": "Purchase", "amount": amount, "owner": "Self",
            "transactionDate": "2026-12-01", "disclosureDate": disc, "assetType": "Stock",
            "link": disc, "assetDescription": sym}


def _snapshot(book):
    return {"filing_period": "2026-12", "total_value": 1, "behavior_summary": {}, "sentiment_text": "",
            "holdings_data": [], "sector_data": [], "raw_hash": "h", "congress_book": book,
            "trade_groups": book.trade_groups, "trade_group": book.trade_groups[0]}


def _persist(monkeypatch, book, stored, sb=None):
    sb = sb or _SB()
    monkeypatch.setattr(hw, "read_stored_filings", stored if callable(stored) else lambda *_: stored)
    monkeypatch.setattr(ws, "invalidate_whale_profile", lambda _w: None, raising=False)
    monkeypatch.setattr("app.services._whale_congress.date", type("D", (), {
        "today": staticmethod(lambda: hw.datetime(2026, 12, 19).date())}), raising=True)
    asyncio.run(_hydrator(sb)._persist("w", _snapshot(book), AnnualReturn(None, None, None, RETURN_UNAVAILABLE)))
    return sb.ops


def _ops(ops, name, verb):
    return [r for n, v, r in ops if (n, v) == (name, verb)]


NEW = [_row("AAPL"), _row("MSFT"), _row("KO")]


def test_a_new_filing_is_written_and_announced_once(monkeypatch):
    book = build_congress_book(NEW, TODAY)
    ops = _persist(monkeypatch, book, [])
    assert len(_ops(ops, "whale_trades", "upsert")[0]) == 3 and _ops(ops, "whale_alerts", "insert")
    assert _ops(ops, "whales", "update")[0]["last_activity_date"] == "2026-12-15"
    snap, = _ops(ops, "whale_filing_snapshots", "upsert")
    assert "congress_book" not in snap and "trade_groups" not in snap


def test_the_same_filing_redated_by_a_day_is_not_announced_again(monkeypatch):
    stored = [StoredFiling(id="g", date="2026-12-14", trade_count=3, trades=[
        {**r, "id": r["ticker"]} for r in build_congress_book(NEW, TODAY).trade_groups[0]["trades"]])]
    ops = _persist(monkeypatch, build_congress_book(NEW, TODAY, feed_floor="2025-11-17"), stored)
    assert not _ops(ops, "whale_alerts", "insert") and not _ops(ops, "whale_trades", "delete")
    assert [g["date"] for g in _ops(ops, "whale_trade_groups", "upsert")[0]] == ["2026-12-14"]
    snap, = _ops(ops, "whale_filing_snapshots", "upsert")
    assert snap["trade_group"]["date"] == "2026-12-14"


def test_an_unreadable_store_writes_no_groups_no_alert_and_resets_the_hash(monkeypatch):
    def boom(*_):
        raise RuntimeError("520")
    ops = _persist(monkeypatch, build_congress_book(NEW, TODAY), boom)
    assert not _ops(ops, "whale_trade_groups", "upsert") and not _ops(ops, "whale_trades", "upsert")
    assert not _ops(ops, "whale_alerts", "insert")
    assert not _ops(ops, "whale_filing_snapshots", "update")        # the hash is never stamped


def test_the_hash_is_stamped_only_after_every_row_landed(monkeypatch):
    """A deploy kills the writer thread mid-whale: a hash already stored would make the next
    sweep skip a whale with half its rows."""
    ops = _persist(monkeypatch, build_congress_book(NEW, TODAY), [])
    snap, = _ops(ops, "whale_filing_snapshots", "upsert")
    assert snap["raw_hash"] is None
    stamp = ops.index(("whale_filing_snapshots", "update", {"raw_hash": "h"}))
    writes = [i for i, (n, v, _r) in enumerate(ops)
              if v != "select" and n in ("whales", "whale_holdings", "whale_trades",
                                         "whale_trade_groups", "whale_sector_allocations")]
    assert max(writes) < stamp


@pytest.mark.parametrize("table", ["whales", "whale_holdings", "whale_sector_allocations",
                                   "whale_trades"])
def test_any_failed_write_withholds_the_hash(monkeypatch, table):
    class Failing(_SB):
        def table(self, name):
            q = super().table(name)
            if name == table:
                def boom():
                    raise RuntimeError("520") if q.verb != "select" else AssertionError
                q.execute = boom
            return q
    ops = _persist(monkeypatch, build_congress_book(NEW, TODAY), [], Failing())
    assert not _ops(ops, "whale_filing_snapshots", "update")


@pytest.mark.parametrize("unread,label,written", [
    (False, "aggressive", {"risk_profile": "aggressive"}),
    (False, None, {"risk_profile": None}),                   # no evidence clears the old badge
    (True, None, {}),                                        # an outage does not
])
def test_a_risk_badge_without_evidence_is_cleared(monkeypatch, unread, label, written):
    sb = _SB()
    monkeypatch.setattr(hw, "read_stored_filings", lambda *_: [])
    book = build_congress_book(NEW, TODAY)
    # The return tile's status has no say in it: its source can be a share price, not FMP's 13F rows.
    _hydrator(sb)._persist_sync("w", {**_snapshot(book), "risk_unread": unread},
                                AnnualReturn(1.0, 5, "13f", RETURN_UNAVAILABLE), label)
    snap, = _ops(sb.ops, "whale_filing_snapshots", "upsert")
    assert "risk_unread" not in snap                          # not a column: PGRST204 drops the write
    update = _ops(sb.ops, "whales", "update")[0]
    assert {k: v for k, v in update.items() if k == "risk_profile"} == written


# ── Off the loop, one writer at a time ───────────────────────────────────────


def test_persist_runs_off_the_loop_and_waits_for_the_live_builds_lock(monkeypatch):
    seen = []
    h = _hydrator()
    monkeypatch.setattr(h, "_persist_sync", lambda *a, **k: seen.append(threading.current_thread()),
                        raising=False)
    monkeypatch.setattr(ws, "invalidate_whale_profile", lambda w: seen.append(w), raising=False)

    async def main():
        async with ws.whale_write_lock("w"):
            task = asyncio.create_task(h._persist("w", {}, None))
            await asyncio.sleep(0.05)
            assert seen == []
            other = asyncio.create_task(h._persist("other", {}, None))
            await other
            assert len(seen) == 2
        await task
    asyncio.run(main())
    assert len(seen) == 4 and seen[0] is not threading.main_thread() and seen[-1] == "w"


def test_the_write_lock_is_not_kept_after_use():
    async def main():
        async with ws.whale_write_lock("gone"):
            assert "gone" in ws._whale_write_locks
    asyncio.run(main())
    asyncio.run(main())                                   # usable from another event loop
    assert "gone" not in ws._whale_write_locks


# ── The live profile build saves by the same rules ───────────────────────────


def _live_sync(monkeypatch, book, pinned_to, current, sb=None, **kw):
    sb = sb or _SB()
    reads = []

    def read(_sb, _w):
        reads.append(1)
        if isinstance(current, Exception):
            raise current
        return current

    async def no_return(*_a, **_k):
        return AnnualReturn(None, None, None, RETURN_UNAVAILABLE)

    svc = ws.WhaleService()
    monkeypatch.setattr(ws, "get_supabase", lambda: sb)
    monkeypatch.setattr(ws, "read_stored_filings", read)
    monkeypatch.setattr(svc, "_compute_best_annual_return", no_return)
    asyncio.run(svc._sync_to_whale_tables(
        "w", [{"ticker": "AAPL"}], [{"name": "Other", "allocation": 100.0}], [], {}, "", 1.0, [],
        **{"whale": {}, "congress": (book, pinned_to), "filing_period": "2026-12", "raw_hash": "h", **kw}))
    return sb.ops, reads


def test_the_live_build_stamps_the_hash_after_every_row(monkeypatch):
    ops, _ = _live_sync(monkeypatch, build_congress_book(NEW, TODAY), [], [])
    assert len(_ops(ops, "whale_trades", "upsert")[0]) == 3
    assert ops[-1] == ("whale_filing_snapshots", "update", {"raw_hash": "h"})


@pytest.mark.parametrize("pinned_to,current", [
    (None, []), ([], RuntimeError("520")),
])
def test_the_live_build_withholds_the_hash_when_the_store_is_unreadable(monkeypatch, pinned_to, current):
    ops, _ = _live_sync(monkeypatch, build_congress_book(NEW, TODAY), pinned_to, current)
    assert not _ops(ops, "whale_trades", "upsert")
    assert not _ops(ops, "whale_filing_snapshots", "update")


@pytest.mark.parametrize("cik, stamped", [("0002026053", False), ("0001067983", True), (None, True)])
def test_the_live_build_stays_open_until_the_old_filers_record_is_read(monkeypatch, cik, stamped):
    """`_live_sync`'s return is unread. Stamped, Ackman kept a blank return until the next filing."""
    ops, _ = _live_sync(monkeypatch, build_congress_book(NEW, TODAY), [], [], whale={"cik": cik})
    assert bool(_ops(ops, "whale_filing_snapshots", "update")) is stamped


def test_a_degraded_live_build_has_no_hash_to_stamp(monkeypatch):
    ops, _ = _live_sync(monkeypatch, build_congress_book(NEW, TODAY), [], [], raw_hash=None)
    assert _ops(ops, "whale_trades", "upsert")
    assert not _ops(ops, "whale_filing_snapshots", "update")


def test_the_live_build_plans_against_what_the_sweep_just_stored(monkeypatch):
    """The sweep stored this filing a day earlier while the profile was being built: written
    from the old plan it became a second copy, and a second push."""
    book = build_congress_book(NEW, TODAY, feed_floor="2025-11-17")
    now = [StoredFiling(id="g", date="2026-12-14", trade_count=3, trades=[
        {**r, "id": r["ticker"]} for r in book.trade_groups[0]["trades"]])]
    ops, reads = _live_sync(monkeypatch, book, [], now)
    assert reads
    assert {g["date"] for up in _ops(ops, "whale_trade_groups", "upsert") for g in up} <= {"2026-12-14"}
    # The rows are repaired in place (an upsert keeps `created_at`), under the stored group.
    assert {r["trade_group_id"] for up in _ops(ops, "whale_trades", "upsert") for r in up} \
        == {"g-2026-12-14"}
