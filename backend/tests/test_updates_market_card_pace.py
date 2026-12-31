"""The market card's sixteen rewrites, spread over the whole trading day (2026-12-30).

The general wire never goes quiet, so `__MARKET__` had evidence for a rewrite at every sweep:
on 12-28, 12-29 and 12-30 production wrote it five times before the bell and eleven times by
12:45-12:59 ET, and then it stood still through the afternoon, the close and the evening. On
12-30 the card still "awaited Fed clues" hours after the minutes had come out at 14:00.

`updates_materiality.market_hold_reason` shares the same sixteen out up to 20:00 ET and keeps
two until the close. These tests PLAY WHOLE DAYS, one sweep every five minutes:

* sections 1-3 on the real gate, against a state row that behaves like the claim RPC;
* section 4 on the real loop body, sweep, claim and state writes (`_run_one_tick`, `run_sweep`,
  `_claim`, `_finish_claim`), with the wire, the writer and the clock faked. No network.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

import pytest

import app.services.updates_insight_sweeper as mod
import app.services.updates_materiality as um
import app.utils.market_hours as hours
from app.services.news_cache_service import MARKET_SCOPE, BulkCorpus
from app.services.ticker_report_cache import current_close_cycle_start
from app.services.updates_insight_sweeper import (
    CRYPTO_OFF_HOURS_INTERVAL_SECONDS,
    NEWS_EVERY_N_CYCLES,
    InsightSweeper,
    _LoopState,
    _run_one_tick,
)
from app.services.updates_materiality import (
    ACTION_GENERATE,
    ACTION_SKIP,
    AFTER_CLOSE_MARKET_RESERVE,
    COOLDOWN_SESSION_SECONDS,
    REASON_AFTER_CLOSE_RESERVED,
    REASON_MARKET_PACED,
    attempt_cap_for,
    daily_cap_for,
    decide,
    market_hold_reason,
    premarket_cap_for,
)
from app.utils.market_hours import (
    ET,
    SESSION_AFTERHOURS,
    SESSION_CLOSED,
    SESSION_PREMARKET,
    SESSION_REGULAR,
    session_phase,
    session_trading_date,
)
from _price_fakes import PriceFromFMPFake

WEDNESDAY = (2026, 12, 30)     # an ordinary trading day
HALF_DAY = (2026, 11, 27)      # the Friday after Thanksgiving: the market closes at 13:00 ET
SATURDAY = (2026, 12, 26)
CHRISTMAS = (2026, 12, 25)     # a Friday

SPY_SIGMA = 0.0083             # so a move is Notable from 0.83%, Unusual from 1.66%


def _et(day, hour, minute=0):
    return datetime(*day, hour, minute, tzinfo=ET)


# ── The state row ────────────────────────────────────────────────────────────


class _StateTable:
    """`updates_insight_state` as the sweeper's Supabase client sees it: the claim of
    migration 089 (ET day roll, both caps, one attempt per grant), 088's success counter and
    the plain upserts / updates between them."""

    def __init__(self):
        self.rows: Dict[str, dict] = {}
        self.claims: List[Tuple[str, int, int, bool]] = []   # scope, daily, attempts, granted

    # the RPCs
    def claim_updates_insight_scope(
        self, p_scope, p_now, p_stale_seconds, p_attempt_cap, p_daily_cap,
    ):
        today = datetime.fromisoformat(p_now).astimezone(ET).date().isoformat()
        row = self.rows.setdefault(p_scope, {"scope": p_scope})
        same_day = row.get("regen_day") == today
        attempts = row.get("attempts_today", 0) if same_day else 0
        done = row.get("regen_count_today", 0) if same_day else 0
        granted = (
            row.get("claim_at") is None and attempts < p_attempt_cap and done < p_daily_cap
        )
        if granted:
            row.update(regen_day=today, attempts_today=attempts + 1, regen_count_today=done,
                       claim_at=p_now)
        self.claims.append((p_scope, p_daily_cap, p_attempt_cap, granted))
        return granted

    def increment_updates_insight_success(self, p_scope):
        self.rows[p_scope]["regen_count_today"] += 1
        return self.rows[p_scope]["regen_count_today"]

    def increment_ai_insight_budget(self, p_day, p_limit):
        return 1

    # the client
    def rpc(self, name, params):
        return _Query(lambda _: getattr(self, name)(**params))

    def table(self, name):
        assert name == mod._STATE_TABLE
        return self

    def select(self, columns):
        return _Query(lambda scopes: [dict(r) for s, r in self.rows.items() if s in scopes])

    def upsert(self, rows, on_conflict):
        rows = rows if isinstance(rows, list) else [rows]
        return _Query(lambda _: [
            self.rows.setdefault(r["scope"], {}).update(r) for r in rows
        ])

    def update(self, patch):
        return _Query(lambda scopes: [
            r.update(patch) for s, r in self.rows.items() if s in scopes
        ])


class _Query:
    def __init__(self, run):
        self._run = run
        self._scopes: Tuple[str, ...] = ()

    def in_(self, column, values):
        self._scopes = tuple(values)
        return self

    def eq(self, column, value):
        return self.in_(column, [value])

    def execute(self):
        return type("_Result", (), {"data": self._run(self._scopes)})()


# ── One day on the gate ──────────────────────────────────────────────────────


@dataclass
class _Day:
    writes: List[Tuple[datetime, str]] = field(default_factory=list)   # ET time, reason
    failures: int = 0
    skips: Counter = field(default_factory=Counter)
    attempts: int = 0

    @property
    def times(self) -> List[str]:
        return [t.strftime("%H:%M") for t, _ in self.writes]

    def between(self, start: str, end: str = "24:00") -> List[str]:
        return [t for t in self.times if start <= t < end]

    def longest_wait(self, start: str, end: str) -> float:
        """Minutes, the longest the card stood still between two rewrites in that part."""
        at = [t for t, _ in self.writes if start <= t.strftime("%H:%M") < end]
        return max((b - a).total_seconds() / 60 for a, b in zip(at, at[1:]))


def _play(
    day,
    *,
    scope: str = MARKET_SCOPE,
    change: Callable[[datetime], Optional[float]] = lambda t: 0.2,
    news: Callable[[datetime], bool] = lambda t: True,
    writer_works: Callable[[datetime], bool] = lambda t: True,
    server_up: Callable[[datetime], bool] = lambda t: True,
    sigma: float = SPY_SIGMA,
    jitter: float = 0.0,
    sweep_takes: float = 0.0,
    seed: int = 1,
    state: Optional[dict] = None,
    **gate_inputs,
) -> _Day:
    """One ET day at one sweep every five minutes, news on every third, and an off-hours pass
    every thirty: the loop's schedule. ``news(t)``: did this news pass find a new story.
    ``change(t)``: the day change in %, None when there is no usable quote. ``writer_works``:
    False = the attempt is spent and no card comes back."""
    rng = random.Random(seed)
    market = scope == MARKET_SCOPE
    caps = {k: v for k, v in gate_inputs.items() if k in ("earnings_window", "report_day")}
    table, out = _StateTable(), _Day()
    if state:
        table.rows[scope] = {"scope": scope, **state}
    now, end = _et(day, 0), _et(day, 0) + timedelta(days=1)
    stories = cycle = 0
    last_pass: Optional[datetime] = None
    while now < end:
        phase = session_phase(now)
        sweeping = news_pass = False
        if phase != SESSION_CLOSED:
            sweeping, news_pass = True, cycle % NEWS_EVERY_N_CYCLES == 0
            cycle += 1
        elif last_pass is None or (now - last_pass).total_seconds() >= (
            CRYPTO_OFF_HOURS_INTERVAL_SECONDS
        ):
            last_pass = now
            sweeping = news_pass = (
                mod._market_rides_along(now, phase) if market else mod.is_crypto_scope(scope)
            )
        if sweeping and server_up(now):
            stories += bool(news_pass and news(now))
            pct = change(now)
            decision = decide(
                scope=scope,
                corpus=[{"external_id": f"story-{stories - i}"} for i in range(3)],
                quote=None if pct is None else {"changePercentage": pct, "marketCap": 4e11},
                state=dict(table.rows.get(scope, {})),
                market_change_percent=0.2,
                close_cycle_start=current_close_cycle_start(now),
                now=now.astimezone(timezone.utc),
                model="m",
                market_active=phase != SESSION_CLOSED,
                is_market_scope=market,
                sigma_daily=sigma,
                session_phase=phase,
                **gate_inputs,
            )
            assert decision.reason != "gate_error"
            if decision.action == ACTION_GENERATE:
                assert table.claim_updates_insight_scope(
                    scope, now.isoformat(), 120,
                    attempt_cap_for(market, **caps), daily_cap_for(market, **caps),
                ), "the gate asked for a rewrite the claim refuses: it is looser than the RPC"
                row = table.rows[scope]
                row["claim_at"] = None
                if writer_works(now):
                    row.update(
                        last_inputset_id=decision.inputset_id,
                        last_price_band=decision.price_band,
                        last_generated_at=now.astimezone(timezone.utc).isoformat(),
                        close_cycle=current_close_cycle_start(now).isoformat(),
                    )
                    table.increment_updates_insight_success(scope)
                    out.writes.append((now, decision.reason))
                else:
                    row["last_failure_at"] = now.astimezone(timezone.utc).isoformat()
                    out.failures += 1
            elif decision.action == ACTION_SKIP:
                out.skips[decision.reason] += 1
            else:
                table.rows.setdefault(scope, {"scope": scope})["close_cycle"] = (
                    current_close_cycle_start(now).isoformat()
                )
        now += timedelta(
            seconds=mod.PRICE_INTERVAL_SECONDS * rng.uniform(1 - jitter, 1 + jitter) + sweep_takes
        )
    out.attempts = table.rows.get(scope, {}).get("attempts_today", 0)
    return out


def _is_spread_over_the_day(day: _Day, *, bell="09:30", close="16:00") -> None:
    """What "spread" means, for a busy day: the allowance and the pre-market share hold, the
    card never stands still for much over an hour once the market is open, and it is
    rewritten after the close, more than once."""
    assert len(day.writes) <= daily_cap_for(True) == 16
    assert len(day.between("00:00", bell)) <= premarket_cap_for(True) == 5
    assert day.longest_wait(bell, "20:00") <= 70, day.times
    assert len(day.between(close)) >= AFTER_CLOSE_MARKET_RESERVE, day.times


# ── 1. The days the task is about ────────────────────────────────────────────


def test_a_busy_day_is_rewritten_about_once_an_hour_until_the_evening():
    day = _play(WEDNESDAY)
    assert day.times == [
        "04:00", "05:00", "06:00", "07:00", "08:00",                            # 5 before the bell
        "09:30", "10:30", "11:30", "12:30", "13:30", "14:30", "15:25",          # the session
        "16:20", "17:15", "18:10", "19:05",                                     # after the close
    ]
    _is_spread_over_the_day(day)


def test_without_the_hold_the_same_day_is_spent_by_noon(monkeypatch):
    """Anti-vacuity, and what production showed: the day player reproduces the freeze."""
    monkeypatch.setattr(um, "market_hold_reason", lambda *a, **kw: None)
    day = _play(WEDNESDAY)
    assert day.times == [
        "04:00", "04:15", "04:30", "04:45", "05:00",
        "09:30", "09:45", "10:00", "10:15", "10:30", "10:45", "11:00", "11:15", "11:30",
        "11:45", "12:00",
    ]


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("sweep_takes", [30, 90, 240])
def test_real_sweeps_are_late_and_uneven(seed, sweep_takes):
    """The loop sleeps 300 s ± 15% BETWEEN sweeps, and a sweep itself takes a while."""
    day = _play(WEDNESDAY, jitter=0.15, sweep_takes=sweep_takes, seed=seed)
    _is_spread_over_the_day(day)
    assert len(day.writes) >= 15, day.times


def test_an_early_close_day_is_rewritten_after_its_close():
    """13:00 ET: the full sweeps stop with the session, and the card rides on the off-hours
    pass until 20:00. That pass reads the market's news as it finds it, and the pre-warmer
    brings new stories every two hours: 13:30 has the session's last ones, then 14:00's,
    16:00's and 18:00's."""
    def _wire(t):
        return t.hour < 13 or (t.hour % 2 == 0 and t.minute < 30)

    day = _play(HALF_DAY, news=_wire)
    assert day.between("00:00", "13:00") == [
        "04:00", "05:00", "06:00", "07:00", "08:00", "09:30", "10:30", "11:30", "12:30",
    ]
    assert day.between("13:00") == ["13:30", "14:30", "16:00", "18:00"]


def test_an_early_close_day_with_a_busy_wire_stays_inside_the_allowance():
    day = _play(HALF_DAY)
    assert day.between("13:00") == [
        "13:30", "14:30", "15:30", "16:30", "17:30", "18:30", "19:30",
    ]
    _is_spread_over_the_day(day, close="13:00")


@pytest.mark.parametrize("day", [SATURDAY, CHRISTMAS])
def test_the_market_is_not_evaluated_on_a_day_without_a_session(day):
    assert _play(day).writes == []


# ── 2. The days that are not ordinary ────────────────────────────────────────


def test_a_big_move_is_written_at_once():
    """Calm until 14:40, then a slide through every class: each new class is written on the
    sweep that sees it (never closer than the cooldown), and the after-close two are kept."""
    def _slide(t):
        minute = t.hour * 60 + t.minute
        return (
            -0.2 if minute < 14 * 60 + 40 else -1.0 if minute < 15 * 60
            else -1.8 if minute < 15 * 60 + 30 else -2.8
        )

    day = _play(WEDNESDAY, change=_slide)
    assert [
        (t.strftime("%H:%M"), reason) for t, reason in day.writes if t.hour in (14, 15)
    ] == [
        ("14:30", "new_articles (3)"),
        ("14:45", "band Typical->Notable (-1.00%)"),      # 14:40 is inside 14:30's cooldown
        ("15:00", "band Notable->Unusual (-1.80%)"),
        ("15:30", "band Unusual->Extreme (-2.80%)"),
    ]
    assert len(day.between("16:00")) == AFTER_CLOSE_MARKET_RESERVE
    assert len(day.writes) == 16


def test_a_market_on_the_edge_of_a_class_does_not_burn_the_day():
    """0.7% and 0.9% in turn, all day, around Notable's 0.83%: a change of class on most
    sweeps, and none of them news worth the budget."""
    day = _play(WEDNESDAY, change=lambda t: 0.9 if (t.hour * 60 + t.minute) // 10 % 2 else 0.7)
    _is_spread_over_the_day(day)


def test_a_wild_day_still_keeps_two_for_after_the_close():
    """From one extreme to calm and back every quarter of an hour: every rewrite is a big
    move. The session may spend its share early; the reserve holds."""
    day = _play(WEDNESDAY, change=lambda t: 3.0 if (t.hour * 60 + t.minute) // 15 % 2 else 0.1)
    assert len(day.between("09:30", "16:00")) == 16 - 5 - AFTER_CLOSE_MARKET_RESERVE
    assert len(day.between("16:00")) == AFTER_CLOSE_MARKET_RESERVE
    assert day.skips[REASON_AFTER_CLOSE_RESERVED] > 0


def test_the_reserve_counts_attempts_too():
    """The writer is down until noon and every attempt fails: two attempts are still there
    after the close. Without the reserve all twenty were gone at 08:45, and the day had no
    card at all."""
    day = _play(WEDNESDAY, writer_works=lambda t: t.hour >= 12)
    assert day.failures == attempt_cap_for(True) - AFTER_CLOSE_MARKET_RESERVE
    assert day.times == ["16:00", "18:00"]
    assert day.attempts == attempt_cap_for(True)


def test_a_late_start_spreads_what_is_left():
    """The server was down until 13:00: nothing is scheduled, so nothing is lost."""
    day = _play(WEDNESDAY, server_up=lambda t: t.hour >= 13)
    assert day.times[0] == "13:00" and len(day.writes) == 16
    assert day.longest_wait("13:00", "20:00") <= 35
    assert len(day.between("16:00")) >= AFTER_CLOSE_MARKET_RESERVE


def test_a_quiet_wire_is_left_alone():
    """No new story all day: only the three-hour floor rewrites the card, as before."""
    day = _play(WEDNESDAY, news=lambda t: False)
    assert {r for _, r in day.writes[1:]} == {"stale_refresh"}
    gaps = [(b - a).total_seconds() for (a, _), (b, _) in zip(day.writes, day.writes[1:])]
    assert min(gaps) >= um.MAX_STALENESS_SECONDS
    assert day.between("16:00")


def test_a_day_without_an_index_quote_is_an_ordinary_day():
    """An unusable quote repeats the last class, so it is never a big move."""
    assert _play(WEDNESDAY, change=lambda t: None).times == _play(WEDNESDAY).times


def test_yesterdays_card_does_not_hold_back_the_first_one_of_the_day():
    evening = {
        "regen_day": "2026-12-29", "regen_count_today": 16, "attempts_today": 16,
        "last_generated_at": _et((2026, 12, 29), 19, 5).isoformat(),
        "last_price_band": "Extreme", "last_inputset_id": "yesterday",
    }
    day = _play(WEDNESDAY, state=evening)
    assert day.times[0] == "04:00"
    _is_spread_over_the_day(day)


# ── 3. The rule itself ───────────────────────────────────────────────────────


def _hold(at, phase=SESSION_REGULAR, *, successes=8, attempts=None, minutes_ago=30.0,
          band="Typical", written="Typical"):
    return market_hold_reason(
        at, phase, successes=successes,
        attempts=successes if attempts is None else attempts,
        last_gen=None if minutes_ago is None else at - timedelta(minutes=minutes_ago),
        band=band, written_band=written,
    )


NOON = _et(WEDNESDAY, 12)


def test_the_wait_is_an_even_share_of_the_rest_of_the_day():
    # Written at 11:30 with eight left: 8.5 h shared by nine gaps = 56 min 40 s.
    at = _et(WEDNESDAY, 11, 30)
    for minutes, expected in ((56, REASON_MARKET_PACED), (57, None)):
        now = at + timedelta(minutes=minutes)
        assert _hold(now, minutes_ago=minutes) == expected
    # Fewer left, longer waits: with four left it is 102 minutes.
    assert _hold(at + timedelta(minutes=100), successes=12, minutes_ago=100) == REASON_MARKET_PACED
    assert _hold(at + timedelta(minutes=103), successes=12, minutes_ago=103) is None


@pytest.mark.parametrize("phase, held", [
    (SESSION_PREMARKET, True), (SESSION_REGULAR, True),
    (SESSION_AFTERHOURS, False), (SESSION_CLOSED, False),
])
@pytest.mark.parametrize("successes, attempts", [(14, 14), (15, 15), (14, 18), (3, 18), (0, 19)])
def test_the_reserve_is_kept_until_the_session_is_over(phase, held, successes, attempts):
    """By successes or by attempts, whichever runs out first; ``closed`` is a half-day's
    afternoon. The last card is hours old, so the pace is not what holds."""
    reason = _hold(NOON, phase, successes=successes, attempts=attempts, minutes_ago=600)
    assert reason == (REASON_AFTER_CLOSE_RESERVED if held else None)


def test_one_more_than_the_reserve_is_not_reserved():
    assert _hold(NOON, successes=13, minutes_ago=600) is None
    assert _hold(NOON, successes=3, attempts=17, minutes_ago=600) is None


@pytest.mark.parametrize("written, band, at_once", [
    ("Typical", "Notable", True), ("Notable", "Unusual", True), ("Unusual", "Extreme", True),
    ("flat", "extreme", True), ("Extreme", "Typical", True), ("Unusual", "Typical", True),
    ("Extreme", "Notable", True),
    ("Typical", "Typical", False), ("Extreme", "Extreme", False),
    # One class down is drift: a move on the edge of a class would never have to wait.
    ("Notable", "Typical", False), ("Unusual", "Notable", False), ("Extreme", "Unusual", False),
    # An unknown class on either side is no news.
    ("unknown", "Extreme", False), (None, "Extreme", False), ("nonsense", "Extreme", False),
    ("Extreme", "unknown", False), ("Extreme", None, False), ("Typical", "unknown", False),
])
def test_which_moves_skip_the_pace(written, band, at_once):
    reason = _hold(NOON, minutes_ago=5, written=written, band=band)
    assert reason == (None if at_once else REASON_MARKET_PACED)


def test_a_big_move_never_skips_the_reserve():
    assert _hold(NOON, successes=14, written="flat", band="extreme") == REASON_AFTER_CLOSE_RESERVED


def test_the_first_card_of_a_row_is_never_paced():
    assert _hold(NOON, successes=0, minutes_ago=None) is None


@pytest.mark.parametrize("day", [SATURDAY, CHRISTMAS])
def test_a_day_without_a_session_holds_nothing(day):
    assert _hold(_et(day, 12), SESSION_CLOSED, successes=15, minutes_ago=1) is None


def test_clock_skew_and_a_naive_clock():
    # A stamp a few seconds ahead of this server's clock is a card just written.
    assert _hold(NOON, minutes_ago=-0.2) == REASON_MARKET_PACED
    # Naive = UTC, never the machine's own zone: 18:00 ET, four left, so half an hour apart.
    aware = datetime(2026, 12, 30, 23, 0, tzinfo=timezone.utc)
    for now in (aware, aware.replace(tzinfo=None)):
        for minutes, expected in ((20, REASON_MARKET_PACED), (40, None)):
            assert market_hold_reason(
                now, SESSION_AFTERHOURS, successes=12, attempts=12,
                last_gen=aware - timedelta(minutes=minutes), band="flat", written_band="flat",
            ) == expected


def _gate(now, state, **over):
    kwargs = dict(
        scope=MARKET_SCOPE, corpus=[{"external_id": "new"}],
        quote={"changePercentage": 0.2}, state=state, market_change_percent=0.2,
        close_cycle_start=now - timedelta(hours=20), now=now, model="m", market_active=True,
        is_market_scope=True, sigma_daily=SPY_SIGMA, session_phase=session_phase(now),
    )
    return decide(**{**kwargs, **over})


def _spent(now, successes, *, attempts=None, minutes_ago=5):
    return {
        "regen_day": now.date().isoformat(), "regen_count_today": successes,
        "attempts_today": successes if attempts is None else attempts,
        "last_generated_at": (now - timedelta(minutes=minutes_ago)).isoformat(),
        "last_price_band": "flat", "last_inputset_id": "older",
    }


def test_the_gate_reports_the_reason_that_lasts_longest():
    """The caps first, then the hold, and `cooldown` only for a rewrite that is really minutes
    away: it is the one reason here that leaves the card reading "checking for updates"."""
    early = _et(WEDNESDAY, 7)
    assert _gate(NOON, _spent(NOON, 16)).reason == "daily_cap"
    assert _gate(NOON, _spent(NOON, 14, attempts=20)).reason == "attempt_cap"
    assert _gate(early, _spent(early, 5)).reason == "premarket_reserved"
    assert _gate(NOON, _spent(NOON, 14)).reason == REASON_AFTER_CLOSE_RESERVED
    assert _gate(NOON, _spent(NOON, 8)).reason == REASON_MARKET_PACED
    crash = {"changePercentage": -2.8}
    assert _gate(NOON, _spent(NOON, 8), quote=crash).reason == "cooldown"
    waited = COOLDOWN_SESSION_SECONDS / 60 + 1
    assert _gate(NOON, _spent(NOON, 8, minutes_ago=waited), quote=crash).action == ACTION_GENERATE


def test_a_hold_leaves_the_fingerprint_for_the_next_look():
    held = _gate(NOON, _spent(NOON, 8))
    due = _gate(NOON, _spent(NOON, 8, minutes_ago=170))
    assert held.action == ACTION_SKIP and due.action == ACTION_GENERATE
    assert (held.inputset_id, held.price_band) == (due.inputset_id, due.price_band)


def test_the_numbers_fit_together():
    # The pre-market share and the reserve leave most of the day's allowance to the session.
    assert premarket_cap_for(True) + AFTER_CLOSE_MARKET_RESERVE <= daily_cap_for(True) // 2
    assert AFTER_CLOSE_MARKET_RESERVE == 2          # what the owner was told (2026-12-30)
    # The pace ends where the sweeps do.
    assert um.MARKET_DAY_END_HOUR_ET * 60 == hours._AFTERHOURS_END


_COMPANY = dict(scope="AAPL", sigma=0.02)
_COIN = dict(scope="BTCUSD", sigma=0.02)


@pytest.mark.parametrize("day, inputs, expected", [
    (WEDNESDAY, _COMPANY, ["04:00", "04:15", "04:30", "09:30", "09:45", "10:00", "10:15",
                           "10:30", "10:45", "11:00"]),
    (WEDNESDAY, dict(_COMPANY, earnings_window=True),
     ["04:00", "04:15", "04:30", "04:45", "05:00", "09:30", "09:45", "10:00", "10:15", "10:30",
      "10:45", "11:00", "11:15", "11:30", "11:45", "12:00"]),
    (WEDNESDAY, dict(_COMPANY, earnings_window=True, report_day=True, earnings_pending_today=True),
     ["04:00", "04:15", "04:30", "04:45", "05:00", "09:30", "09:45", "10:00", "10:15", "10:30",
      "10:45", "11:00", "11:15", "11:30", "11:45", "12:00",
      "16:00", "16:30", "17:00", "17:30", "18:00", "18:30"]),
    (HALF_DAY, _COMPANY, ["04:00", "04:15", "04:30", "09:30", "09:45", "10:00", "10:15",
                          "10:30", "10:45", "11:00"]),
    (WEDNESDAY, _COIN, ["00:00", "01:00", "02:00", "09:30", "09:45", "10:00", "10:15",
                        "10:30", "10:45", "11:00"]),
    (SATURDAY, _COIN, [f"{h:02d}:00" for h in range(10)]),
], ids=["company", "company-earnings-window", "company-report-day", "company-half-day", "coin",
        "coin-saturday"])
def test_companies_and_coins_keep_their_day(day, inputs, expected):
    """Pinned from the code BEFORE the pace (2026-12-30): not one minute moved."""
    assert _play(day, **inputs).times == expected


def test_the_hold_is_never_asked_about_a_company_or_a_coin(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("the market card's pace was applied to another scope")

    monkeypatch.setattr(um, "market_hold_reason", _boom)
    for scope in ("AAPL", "BTCUSD"):
        d = _gate(NOON, _spent(NOON, 5, minutes_ago=30), scope=scope, is_market_scope=False)
        assert d.action == ACTION_GENERATE, d.reason       # a raise would read "gate_error"


# ── 4. The same days through the real sweep ──────────────────────────────────


UNIVERSE = [MARKET_SCOPE, "AAPL", "BTCUSD", "ETHUSD"]


class _Sweeper(InsightSweeper):
    """The REAL sweep, gate, claim and state writes. Faked: the wire (every refresh of a scope
    brings it one story), the writer, the quotes and the clock."""

    def __init__(self, *, wakes: Optional[Dict[str, int]] = None):
        self.supabase = _StateTable()
        self.fmp = self
        self.price = PriceFromFMPFake(self)
        self.vol = self.news = self.insights = self
        self._enrich_day, self._enrich_count = None, 0
        self.now = _et(WEDNESDAY, 0)
        self.wakes = wakes or {}                  # scope → the ET hour its wire starts
        self.stories: Dict[str, List[dict]] = {}
        self.written: List[Tuple[str, datetime, dict]] = []
        self.refreshed: List[Tuple[datetime, List[str]]] = []
        self.enriched: List[Tuple[datetime, List[str]]] = []
        self.quoted: List[Tuple[datetime, List[str]]] = []
        self.stamped: List[Tuple[datetime, List[str], bool]] = []

    def add_stories(self, scopes):
        for s in scopes:
            if self.now.astimezone(ET).hour >= self.wakes.get(s, 0):
                rows = self.stories.setdefault(s, [])
                rows.insert(0, {
                    "external_id": f"{s}-{len(rows)}",
                    "headline": f"{s} signs a multiyear cloud contract with a hospital network",
                    "published_at": self.now.astimezone(timezone.utc).isoformat(),
                })

    async def _universe(self):
        return list(UNIVERSE)

    def _company_names(self, scopes):
        return mod._MarkedRead(complete=True)

    async def get_batch_quotes_bulk(self, symbols):
        self.quoted.append((self.now, sorted(symbols)))
        session = session_trading_date(self.now).isoformat()
        return [
            {"symbol": s, "price": 100.0, "changePercentage": 0.2, "marketCap": 4e11,
             **({} if mod.is_crypto_scope(s) else {"changeSession": session})}
            for s in symbols
        ]

    async def get_sigmas_bulk(self, symbols):
        return {s: SPY_SIGMA if s == mod.MARKET_INDEX_SYMBOL else 0.02 for s in symbols}

    async def _refresh_news(self, scopes):
        self.refreshed.append((self.now, list(scopes)))
        self.add_stories(scopes)

    def get_cached_bulk(self, scopes, limit):
        return BulkCorpus({s: self.stories.get(s, [])[:limit] for s in scopes}, complete=True)

    async def _enrich_windows(self, corpora, scopes, now):
        self.enriched.append((self.now, list(scopes)))
        return 0, 0

    async def generate_and_store(self, **kwargs):
        self.written.append((kwargs["scope"], self.now, kwargs))
        return {"headline": "h"}

    async def mark_verified_current(self, scopes, market_active):
        self.stamped.append((self.now, list(scopes), market_active))

    async def touch(self, scope, market_active):
        pass

    async def _notify_watchers(self, *args, **kwargs):
        pass

    def times(self, scope):
        return [t.astimezone(ET).strftime("%H:%M") for s, t, _ in self.written if s == scope]


async def _live(monkeypatch, day, sweeper: _Sweeper) -> Dict[str, list]:
    """The loop body on a five-minute clock from midnight to midnight ET. The two-hourly news
    pre-warmer runs beside it, as in production (`main._run_news_pre_warmer`). Returns what
    the gate was asked, per scope."""
    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return sweeper.now.astimezone(tz or timezone.utc)

    asked: Dict[str, list] = {s: [] for s in UNIVERSE}
    real_decide = um.decide

    def _spy(**kwargs):
        decision = real_decide(**kwargs)
        asked[kwargs["scope"]].append((kwargs, decision))
        return decision

    async def _nobody(now, *, fmp):
        return frozenset()

    async def _no_statuses(now, *, fmp, symbols):
        return {}

    monkeypatch.setattr(mod, "datetime", _Clock)
    monkeypatch.setattr(mod, "is_market_active", lambda: hours.is_market_active(sweeper.now))
    monkeypatch.setattr(mod, "decide", _spy)
    monkeypatch.setattr(mod, "symbols_in_earnings_window", _nobody)
    monkeypatch.setattr(mod, "earnings_statuses_for", _no_statuses)
    monkeypatch.setattr(mod.settings, "WIDGET_PUSH_ENABLED", False)
    loop = _LoopState()
    for tick in range(24 * 12):
        sweeper.now = _et(day, 0) + timedelta(minutes=5 * tick)
        if tick % 24 == 0:
            sweeper.add_stories(UNIVERSE)
        await _run_one_tick(
            sweeper, loop, market_active=mod.is_market_active(), monotonic=300.0 * tick,
        )
    return asked


def _assert_every_market_claim_kept_the_full_caps(sweeper):
    claims = [c for c in sweeper.supabase.claims if c[0] == MARKET_SCOPE]
    assert claims and {c[1:3] for c in claims} == {(16, 20)}
    assert all(c[3] for c in sweeper.supabase.claims), "a claim was refused: gate and RPC disagree"


@pytest.mark.asyncio
async def test_a_busy_day_through_the_real_sweep(monkeypatch):
    sweeper = _Sweeper()
    asked = await _live(monkeypatch, WEDNESDAY, sweeper)

    assert sweeper.times(MARKET_SCOPE) == _play(WEDNESDAY).times
    assert sweeper.times("AAPL") == _play(WEDNESDAY, **_COMPANY).times
    assert sweeper.times("BTCUSD") == _play(WEDNESDAY, **_COIN).times
    _assert_every_market_claim_kept_the_full_caps(sweeper)

    # A held card is stamped checked on every look, so it never says "checking for updates":
    # from the first card on, no two stamps or rewrites are further apart than its 15-minute
    # freshness while the market is open.
    alive = sorted(
        [t for t, scopes, _ in sweeper.stamped if MARKET_SCOPE in scopes]
        + [t for s, t, _ in sweeper.written if s == MARKET_SCOPE]
    )
    assert alive[0] == _et(WEDNESDAY, 4) and alive[-1] == _et(WEDNESDAY, 19, 55)
    assert max(b - a for a, b in zip(alive, alive[1:])) <= timedelta(minutes=5)
    # Why it was not rewritten is one SELECT away.
    assert sweeper.supabase.rows[MARKET_SCOPE]["last_skip_reason"] == "daily_cap"
    assert {REASON_MARKET_PACED} <= {d.reason for _, d in asked[MARKET_SCOPE]}


@pytest.mark.asyncio
async def test_an_early_close_day_through_the_real_sweep(monkeypatch):
    sweeper = _Sweeper(wakes={"ETHUSD": 12})
    asked = await _live(monkeypatch, HALF_DAY, sweeper)

    assert sweeper.times(MARKET_SCOPE) == [
        "04:00", "05:00", "06:00", "07:00", "08:00", "09:30", "10:30", "11:30", "12:30",
        "13:30", "14:30", "16:00", "18:00",
    ]
    _assert_every_market_claim_kept_the_full_caps(sweeper)

    # The whole afternoon without a paid look at the market's news: the pre-warmer has it.
    close, evening = _et(HALF_DAY, 13), _et(HALF_DAY, 20)
    for calls in (sweeper.refreshed, sweeper.enriched):
        afternoon = [scopes for t, scopes in calls if close <= t < evening]
        assert afternoon and all(set(s) == {"BTCUSD", "ETHUSD"} for s in afternoon)
    # Judged on SPY's own row, as closed; the coins beside it without any index move.
    looks = [kw for kw, _ in asked[MARKET_SCOPE] if kw["now"] >= close]
    assert len(looks) == 14                                  # every 30 minutes, 13:00 to 19:30
    assert all(kw["quote"]["symbol"] == "SPY" and kw["market_active"] is False for kw in looks)
    assert all(
        kw["market_change_percent"] is None for kw, _ in asked["ETHUSD"] if kw["now"] >= close
    )
    # Stamped with the closed market's freshness, and gone from 20:00 on.
    stamps = [(t, active) for t, s, active in sweeper.stamped if t >= close and MARKET_SCOPE in s]
    assert stamps and all(active is False and t < evening for t, active in stamps)
    assert all(t < evening for s, t, _ in sweeper.written if s == MARKET_SCOPE)


@pytest.mark.asyncio
async def test_the_ride_changes_nothing_for_the_coins(monkeypatch):
    """The same early-close day with and without the market card on board: the coins get the
    same gate inputs, writes, refreshes and stamps, to the last argument."""
    def _coins(sweeper, asked):
        return (
            {s: asked[s] for s in ("BTCUSD", "ETHUSD")},
            [w for w in sweeper.written if mod.is_crypto_scope(w[0])],
            [(t, [s for s in scopes if mod.is_crypto_scope(s)]) for t, scopes in sweeper.refreshed],
            [(t, [s for s in scopes if mod.is_crypto_scope(s)], a)
             for t, scopes, a in sweeper.stamped],
        )

    with monkeypatch.context() as ride:
        with_ride = _Sweeper(wakes={"ETHUSD": 12})
        first = _coins(with_ride, await _live(ride, HALF_DAY, with_ride))
    with monkeypatch.context() as no_ride:
        no_ride.setattr(mod, "_market_rides_along", lambda now, phase: False)
        without = _Sweeper(wakes={"ETHUSD": 12})
        second = _coins(without, await _live(no_ride, HALF_DAY, without))
    assert first == second
    # Anti-vacuity: a coin whose news began at noon is written in the afternoon passes.
    assert with_ride.times("ETHUSD") == [
        "12:00", "12:15", "12:30", "12:45", "14:00", "15:00", "16:00", "17:00", "18:00", "19:00",
    ]
    assert not [t for t in without.times(MARKET_SCOPE) if t >= "13:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize("day", [WEDNESDAY, SATURDAY, CHRISTMAS])
async def test_every_other_off_hours_pass_stays_coins_only(monkeypatch, day):
    sweeper = _Sweeper()
    asked = await _live(monkeypatch, day, sweeper)
    assert all(hours.is_market_active(kw["now"]) for kw, _ in asked[MARKET_SCOPE])
    closed = [symbols for t, symbols in sweeper.quoted if not hours.is_market_active(t)]
    assert closed and all(s == ["BTCUSD", "ETHUSD"] for s in closed), "SPY has no use at night"


@pytest.mark.parametrize("at, rides", [
    (_et(HALF_DAY, 12, 59), False),          # still the session: the full sweep has it
    (_et(HALF_DAY, 13), True),
    (_et(HALF_DAY, 19, 59), True),
    (_et(HALF_DAY, 20), False),
    (_et(HALF_DAY, 3), False),               # the night before the half-day
    (_et((2026, 12, 24), 14), True),
    (_et(WEDNESDAY, 14), False), (_et(WEDNESDAY, 17), False),
    (_et(WEDNESDAY, 21), False), (_et(WEDNESDAY, 3), False),
    (_et(SATURDAY, 14), False), (_et(CHRISTMAS, 14), False),
])
def test_the_market_rides_along_on_an_early_close_afternoon_only(at, rides):
    utc = at.astimezone(timezone.utc)
    assert mod._market_rides_along(utc, session_phase(utc)) is rides


def test_a_held_market_card_counts_as_checked():
    for reason in (REASON_MARKET_PACED, REASON_AFTER_CLOSE_RESERVED):
        assert InsightSweeper._stamp_current(reason, None, False) is True
        assert reason in mod._CAP_REASONS       # policy, not a look at the card's content
