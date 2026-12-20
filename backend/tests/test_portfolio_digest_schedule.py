"""The Saturday-morning weekly summary job and its record (`portfolio_digest_schedule.py`, migration 220).

Owner 2026-12-13: "Saturday morning, no button (Recommended)"; for "the users who turn on the
portfolio insights"; "Every portfolio with 2+ holdings"; "Yes, keep it on the server"; "New
wording, ask once more (Recommended)". Pins: the slot (Saturday 07:00 ET across DST), the two
switches read first (off = no I/O), who gets a summary (record + today's permission minimum + plan),
the per-run spend ceiling (logged, never silent), what is retried (infrastructure only — a refused
write is never paid for three times), the day claim / kill switch / attempt cap, and the record's
writes. No network: every read and the service are stubs.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone, tzinfo
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services import notification_jobs
from app.services import portfolio_digest_schedule as job

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", True)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_ENABLED", True)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", 5)
    monkeypatch.setattr(settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", 4)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 2)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS", 500)
    job._logged_once.clear()
    yield


# ── the slot ────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("utc,due", [
    (datetime(2026, 12, 12, 11, 59, tzinfo=UTC), False),   # Sat 06:59 EST
    (datetime(2026, 12, 12, 12, 0, tzinfo=UTC), True),     # Sat 07:00 EST
    (datetime(2026, 12, 12, 16, 59, tzinfo=UTC), True),    # Sat 11:59 EST (the window's last minute)
    (datetime(2026, 12, 12, 17, 0, tzinfo=UTC), False),    # Sat 12:00 EST: the window has closed
    (datetime(2026, 12, 12, 17, 59, tzinfo=UTC), False),   # Sat 12:59 EST
    (datetime(2026, 12, 12, 23, 0, tzinfo=UTC), False),    # Sat 18:00 EST: a restart adds no attempt
    (datetime(2026, 12, 13, 5, 0, tzinfo=UTC), False),     # Sun 00:00 EST
    (datetime(2026, 12, 13, 14, 0, tzinfo=UTC), False),    # Sun 09:00 EST
    (datetime(2026, 12, 11, 23, 0, tzinfo=UTC), False),    # Fri 18:00 EST
    (datetime(2026, 7, 11, 11, 0, tzinfo=UTC), True),      # Sat 07:00 EDT
    (datetime(2026, 7, 11, 10, 59, tzinfo=UTC), False),    # Sat 06:59 EDT
    (datetime(2026, 7, 11, 15, 59, tzinfo=UTC), True),     # Sat 11:59 EDT
    (datetime(2026, 7, 11, 16, 0, tzinfo=UTC), False),     # Sat 12:00 EDT
])
def test_due_only_on_saturday_from_seven_to_noon_new_york_time(utc, due):
    assert job.is_due(utc) is due


# Saturdays around the DST changes: Oct 31 2026 is EDT (DST ends Sun Nov 1), Nov 7 2026 EST,
# Mar 13 2027 EST (DST starts Sun Mar 14), Mar 20 2027 EDT.
@pytest.mark.parametrize("day,utc_hours", [
    (date(2026, 10, 31), (11, 13, 15)),
    (date(2026, 11, 7), (12, 14, 16)),
    (date(2026, 12, 12), (12, 14, 16)),
    (date(2027, 3, 13), (12, 14, 16)),
    (date(2027, 3, 20), (11, 13, 15)),
])
def test_the_retry_slots_are_seven_nine_and_eleven_new_york_wall_time(day, utc_hours):
    assert job.run_slots(day) == [datetime(day.year, day.month, day.day, h, tzinfo=UTC)
                                  for h in utc_hours]
    assert [s.astimezone(job.ET).strftime("%H:%M") for s in job.run_slots(day)] == \
        ["07:00", "09:00", "11:00"]


def test_no_slot_is_ever_built_at_or_past_the_window_end(monkeypatch):
    monkeypatch.setattr(job, "MAX_ATTEMPTS_PER_DAY", 5)      # 07, 09, 11, (13), (15)
    assert [s.astimezone(job.ET).hour for s in job.run_slots(date(2026, 12, 12))] == [7, 9, 11]


def _et(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=job.ET).astimezone(UTC)


@pytest.mark.parametrize("ended,next_slot", [
    (_et(2026, 12, 12, 7, 40), _et(2026, 12, 12, 9)),
    (_et(2026, 12, 12, 9, 30), _et(2026, 12, 12, 11)),
    (_et(2026, 12, 12, 7, 0), _et(2026, 12, 12, 9)),         # a slot is never "still ahead" of itself
    (_et(2026, 12, 12, 9, 0), _et(2026, 12, 12, 11)),
    (_et(2026, 12, 12, 6, 30), _et(2026, 12, 12, 7)),
    (_et(2026, 10, 31, 7, 40), _et(2026, 10, 31, 9)),        # EDT
    (_et(2026, 10, 31, 9, 30), _et(2026, 10, 31, 11)),
    (_et(2026, 11, 7, 7, 40), _et(2026, 11, 7, 9)),          # EST
    (_et(2027, 3, 13, 9, 30), _et(2027, 3, 13, 11)),         # EST, the day before DST starts
])
def test_a_retry_waits_for_the_next_fixed_slot(ended, next_slot):
    assert job.retry_wait(ended) == (next_slot - ended).total_seconds()


@pytest.mark.parametrize("ended,next_saturday", [
    (_et(2026, 12, 12, 11, 30), _et(2026, 12, 19, 7)),
    (_et(2026, 12, 12, 11, 0), _et(2026, 12, 19, 7)),
    (_et(2026, 12, 12, 11, 59), _et(2026, 12, 19, 7)),
    (_et(2026, 10, 31, 11, 30), _et(2026, 11, 7, 7)),        # EDT → EST across the change
    (_et(2027, 3, 13, 11, 30), _et(2027, 3, 20, 7)),         # EST → EDT across the change
])
def test_after_the_last_slot_the_wait_is_until_next_saturdays_run(ended, next_saturday):
    assert job.retry_wait(ended) is None
    assert job.next_run(ended) == next_saturday


@pytest.mark.parametrize("when", [_et(2026, 12, 13, 7, 30), _et(2026, 12, 11, 8, 0)])
def test_no_retry_slot_on_any_other_day(when):
    assert job.retry_wait(when) is None


@pytest.mark.parametrize("fn", [job.retry_wait, job.run_start])
def test_the_slot_math_refuses_a_naive_clock(fn):
    with pytest.raises(ValueError):
        fn(datetime(2026, 12, 12, 12, 0))


@pytest.mark.parametrize("now,start", [
    (datetime(2026, 12, 12, 16, 30, tzinfo=UTC), datetime(2026, 12, 12, 12, 0, tzinfo=UTC)),
    (datetime(2026, 10, 31, 15, 30, tzinfo=UTC), datetime(2026, 10, 31, 11, 0, tzinfo=UTC)),
    # 01:30 UTC Sunday is still Saturday 20:30 EST: the run start is Saturday's 07:00 ET
    (datetime(2026, 12, 13, 1, 30, tzinfo=UTC), datetime(2026, 12, 12, 12, 0, tzinfo=UTC)),
])
def test_the_run_start_is_seven_new_york_time_on_the_runs_own_day(now, start):
    assert job.run_start(now) == start


@pytest.mark.parametrize("now,expected", [
    # Friday → the next morning (EST)
    (datetime(2026, 12, 11, 20, 0, tzinfo=UTC), datetime(2026, 12, 12, 12, 0, tzinfo=UTC)),
    # exactly the slot → a week later, never the same instant
    (datetime(2026, 12, 12, 12, 0, tzinfo=UTC), datetime(2026, 12, 19, 12, 0, tzinfo=UTC)),
    # DST starts Sun Mar 8 2026: Sat Mar 7 is EST (12:00 UTC), Sat Mar 14 EDT (11:00 UTC)
    (datetime(2026, 3, 6, 0, 0, tzinfo=UTC), datetime(2026, 3, 7, 12, 0, tzinfo=UTC)),
    (datetime(2026, 3, 7, 13, 0, tzinfo=UTC), datetime(2026, 3, 14, 11, 0, tzinfo=UTC)),
    # DST ends Sun Nov 1 2026: Sat Oct 31 EDT, Sat Nov 7 EST
    (datetime(2026, 10, 30, 0, 0, tzinfo=UTC), datetime(2026, 10, 31, 11, 0, tzinfo=UTC)),
    (datetime(2026, 10, 31, 11, 30, tzinfo=UTC), datetime(2026, 11, 7, 12, 0, tzinfo=UTC)),
])
def test_the_next_run_is_the_next_saturday_seven_am_new_york(now, expected):
    assert job.next_run(now) == expected


def test_a_naive_clock_is_refused():
    with pytest.raises(ValueError):
        job.next_run(datetime(2026, 12, 12, 12, 0))


@pytest.mark.parametrize("digest,schedule,on", [
    (True, True, True), (False, True, False), (True, False, False),
    ("true", True, False), (True, 1, False),
])
def test_both_switches_must_be_exactly_true(monkeypatch, digest, schedule, on):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", digest)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_ENABLED", schedule)
    assert job.switches_on() is on


# ── who gets a summary ──────────────────────────────────────────────────────────────────────


def test_eligible_needs_the_saturday_permission_and_a_paid_plan():
    records = [
        {"user_id": "u-pro", "consent_version": 5},
        {"user_id": "u-max", "consent_version": 9},
        {"user_id": "u-v4", "consent_version": 4},            # the chat permission only
        {"user_id": "u-free", "consent_version": 5},
        {"user_id": "u-norow", "consent_version": 5},          # no users row
        {"user_id": "u-bool", "consent_version": True},
        {"user_id": "u-str", "consent_version": "5"},
        {"user_id": "u-none", "consent_version": None},
        {"user_id": "", "consent_version": 5},
        {"consent_version": 5},
        "not a row",
        {"user_id": "u-pro", "consent_version": 5},            # a duplicate
    ]
    # Max is stored as "premium" (entitlements.TIER_MAX); an unknown name is Free.
    tiers = {"u-pro": "pro", "u-max": "premium", "u-v4": "pro", "u-free": "max",
             "u-bool": "pro", "u-str": "pro", "u-none": "pro"}
    users, skipped = job.eligible_users(records, tiers, 5)
    assert users == ["u-max", "u-pro"]
    assert skipped == {"permission_old": 4, "plan": 2, "malformed": 4}


def test_a_raised_minimum_drops_the_older_permission():
    users, skipped = job.eligible_users([{"user_id": "u", "consent_version": 5}], {"u": "pro"}, 6)
    assert users == [] and skipped["permission_old"] == 1


def test_builds_are_ordered_by_account_then_the_accounts_own_order_and_cut_at_the_ceiling():
    portfolios = [
        {"id": "p3", "user_id": "u2", "sort_order": 0},
        {"id": "p2", "user_id": "u1", "sort_order": 1},
        {"id": "p1", "user_id": "u1", "sort_order": 0},
        {"id": "p9", "user_id": "u-not-eligible", "sort_order": 0},
        {"id": "p1", "user_id": "u1", "sort_order": 0},       # a duplicate id
        {"id": "", "user_id": "u1"},
        {"id": "p4", "user_id": "u2", "sort_order": True},    # a bool is not an order → 0
        "junk",
    ]
    planned, dropped = job.plan_builds(["u1", "u2"], portfolios, 3)
    assert planned == [("u1", "p1"), ("u1", "p2"), ("u2", "p3")]
    assert dropped == [("u2", "p4")]
    assert job.plan_builds(["u1"], portfolios, 0) == ([], [("u1", "p1"), ("u1", "p2")])


# ── one run ─────────────────────────────────────────────────────────────────────────────────


class _Service:
    def __init__(self, outcomes=None, delay=0.0):
        self.outcomes = outcomes or {}
        self.delay = delay
        self.calls: list = []
        self.since: list = []
        self.active = 0
        self.peak = 0

    async def build_scheduled(self, user_id, portfolio_id, *, tried_since):
        self.calls.append((user_id, portfolio_id))
        self.since.append(tried_since)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            outcome = self.outcomes.get(portfolio_id, "ready")
            if isinstance(outcome, BaseException):
                raise outcome
            if callable(outcome):
                outcome = outcome()
            if outcome == "already_tried":       # the service's ScheduledSkipResponse
                return SimpleNamespace(status="none", job_outcome="already_tried")
            return SimpleNamespace(status=outcome)
        finally:
            self.active -= 1


@pytest.fixture
def reads(monkeypatch):
    state = SimpleNamespace(
        records=[{"user_id": "u1", "consent_version": 5}, {"user_id": "u2", "consent_version": 5}],
        tiers={"u1": "pro", "u2": "premium"},
        portfolios=[{"id": "p1", "user_id": "u1", "sort_order": 0},
                    {"id": "p2", "user_id": "u1", "sort_order": 1},
                    {"id": "p3", "user_id": "u2", "sort_order": 0}],
        fail=None, calls=[],
    )

    async def records():
        state.calls.append("records")
        if state.fail == "records":
            raise RuntimeError("records down")
        return list(state.records)

    async def tiers(ids):
        state.calls.append(("tiers", tuple(ids)))
        if state.fail == "tiers":
            raise RuntimeError("users down")
        return dict(state.tiers)

    async def portfolios(ids):
        state.calls.append(("portfolios", tuple(ids)))
        if state.fail == "portfolios":
            raise RuntimeError("portfolios down")
        return [p for p in state.portfolios if p["user_id"] in ids]

    async def one_record(user_id):
        state.calls.append(("one_record", user_id))
        if state.fail == "one_record":
            raise RuntimeError("record down")
        return [r for r in state.records if r.get("user_id") == user_id]

    monkeypatch.setattr(job, "_read_records", records)
    monkeypatch.setattr(job, "_read_one_record", one_record)
    monkeypatch.setattr(job, "_read_tiers", tiers)
    monkeypatch.setattr(job, "_read_portfolios", portfolios)
    return state


_NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
#: A failed run that woke at 07:00 ET and took a moment waits for the 09:00 slot: two hours less
#: the run's own (test-sized) duration.
_TO_NINE = pytest.approx(job.RETRY_SECONDS, abs=1.0)


@pytest.mark.asyncio
async def test_a_run_writes_every_portfolio_of_every_eligible_account(reads):
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert sorted(service.calls) == [("u1", "p1"), ("u1", "p2"), ("u2", "p3")]
    assert out["ok"] is True and out["items"] == 3 and out["failures"] == []


@pytest.mark.asyncio
async def test_switched_off_reads_nothing_and_writes_nothing(reads, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_ENABLED", False)
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert out["ok"] is True and reads.calls == [] and service.calls == []


@pytest.mark.asyncio
async def test_todays_minimum_is_read_at_run_time(reads, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", 6)
    reads.records = [{"user_id": "u1", "consent_version": 5}, {"user_id": "u2", "consent_version": 6}]
    service = _Service()
    await job.run_scheduled_digests(_NOW, service=service)
    assert service.calls == [("u2", "p3")]


@pytest.mark.asyncio
async def test_a_lapsed_plan_gets_no_summary(reads):
    reads.tiers = {"u1": "free", "u2": "premium"}
    service = _Service()
    await job.run_scheduled_digests(_NOW, service=service)
    assert service.calls == [("u2", "p3")]


@pytest.mark.parametrize("which", ["records", "tiers", "portfolios"])
@pytest.mark.asyncio
async def test_a_failed_read_writes_nothing_and_fails_the_run(reads, which):
    reads.fail = which
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert out["ok"] is False and service.calls == []
    assert which in out["failures"][0] or "down" in out["failures"][0]


@pytest.mark.parametrize("outcome", ["ready", "not_enough_data", "capped", "degraded"])
@pytest.mark.asyncio
async def test_content_outcomes_end_the_day(reads, outcome):
    out = await job.run_scheduled_digests(_NOW, service=_Service({"p2": outcome}))
    assert out["ok"] is True and out["counts"][outcome] >= 1


@pytest.mark.parametrize("outcome", ["unavailable", "generating", RuntimeError("model down")])
@pytest.mark.asyncio
async def test_infrastructure_failures_fail_the_run_so_it_is_retried(reads, outcome):
    out = await job.run_scheduled_digests(_NOW, service=_Service({"p2": outcome}))
    assert out["ok"] is False
    assert any(f.startswith("p2:") for f in out["failures"])
    assert out["counts"]["ready"] == 2, "one failure never stops the other portfolios"


@pytest.mark.asyncio
async def test_an_unexpected_status_is_logged_not_retried(reads, caplog):
    caplog.set_level(logging.ERROR, logger=job.__name__)
    out = await job.run_scheduled_digests(_NOW, service=_Service({"p1": "consent_required"}))
    assert out["ok"] is True
    assert any("unexpected outcome consent_required" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_the_ceiling_is_logged_never_silent(reads, monkeypatch, caplog):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS", 2)
    caplog.set_level(logging.WARNING, logger=job.__name__)
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    # Which account is cut is the week's shuffle (`plan_builds`); 2 of the 3 are written, the
    # account's portfolios together, and the one cut is named in the warning.
    assert len(service.calls) == 2 and out["past_ceiling"] == 1
    cut = ({("u1", "p1"), ("u1", "p2"), ("u2", "p3")} - set(service.calls)).pop()
    assert any("past the per-run ceiling" in r.getMessage() and cut[1] in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_concurrency_is_bounded(reads, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)
    service = _Service(delay=0.02)
    await job.run_scheduled_digests(_NOW, service=service)
    assert service.peak == 1 and len(service.calls) == 3


@pytest.mark.asyncio
async def test_switching_off_mid_run_stops_the_rest(reads, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)

    def off_after_first():
        monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_ENABLED", False)
        return "ready"

    service = _Service({"p1": off_after_first})
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert service.calls == [("u1", "p1")]
    assert out["counts"].get("switched_off") == 2


# ── already tried this morning (review 2026-12-14: a retry never pays again) ────────────────


@pytest.mark.asyncio
async def test_every_build_is_told_the_runs_start(reads):
    service = _Service()
    late = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)          # the 11:00 EST slot
    await job.run_scheduled_digests(late, service=service)
    assert service.since == [datetime(2026, 12, 12, 12, 0, tzinfo=UTC)] * 3


@pytest.mark.asyncio
async def test_already_tried_is_a_content_outcome_counted_apart(reads, caplog):
    caplog.set_level(logging.INFO, logger=job.__name__)
    out = await job.run_scheduled_digests(_NOW, service=_Service({"p1": "already_tried",
                                                                  "p3": "already_tried"}))
    assert out["ok"] is True and out["failures"] == []
    assert out["counts"] == {"already_tried": 2, "ready": 1}
    assert out["already_tried"] == 2 and out["items"] == 1
    summary = [r.getMessage() for r in caplog.records if "run ok:" in r.getMessage()]
    assert len(summary) == 1 and "already_tried=2" in summary[0]
    assert not any("unexpected outcome" in r.getMessage() for r in caplog.records), \
        "already_tried is never read as its public status ('none')"


def test_the_already_tried_name_is_the_services():
    from app.services import portfolio_digest_service as svc

    assert job.ALREADY_TRIED == svc.JOB_OUTCOME_ALREADY_TRIED == svc.ScheduledSkipResponse.job_outcome
    assert job.ALREADY_TRIED in job.CONTENT_OUTCOMES and job.ALREADY_TRIED not in job.RETRY_OUTCOMES


# ── the kill switch during a run (review 2026-12-14) ────────────────────────────────────────


class _JobState:
    """The `notification_job_state` reader the run shares with `tick`."""

    def __init__(self, answers):
        self.answers = list(answers)      # one per read; the last repeats; an Exception raises
        self.reads = 0

    def install(self, monkeypatch):
        def read_state(name):
            assert name == job.JOB_PORTFOLIO_DIGEST_WEEKLY
            self.reads += 1
            a = self.answers[min(self.reads, len(self.answers)) - 1]
            if isinstance(a, BaseException):
                raise a
            return a

        monkeypatch.setattr(notification_jobs, "scheduled_job_state", read_state)
        return self


@pytest.mark.asyncio
async def test_the_kill_switch_flipped_mid_run_stops_the_builds_not_yet_started(reads, monkeypatch, caplog):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)
    monkeypatch.setattr(job, "KILL_SWITCH_RECHECK_SECONDS", 0.0)
    caplog.set_level(logging.WARNING, logger=job.__name__)
    state = _JobState([{"enabled": True}]).install(monkeypatch)

    def flip():
        state.answers = [{"enabled": False}]
        return "ready"

    service = _Service({"p1": flip})
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert service.calls == [("u1", "p1")]
    assert out["counts"] == {"ready": 1, "switched_off": 2} and out["ok"] is True
    assert state.reads == 2, "once it reads off it stays off: no read for the third build"
    assert any("kill switch" in r.getMessage() and "mid-run" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("failure", [None, RuntimeError("supabase down")])
@pytest.mark.asyncio
async def test_a_failed_kill_switch_read_mid_run_keeps_building(reads, monkeypatch, caplog, failure):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)
    monkeypatch.setattr(job, "KILL_SWITCH_RECHECK_SECONDS", 0.0)
    caplog.set_level(logging.WARNING, logger=job.__name__)
    state = _JobState([failure]).install(monkeypatch)
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert len(service.calls) == 3 and out["counts"] == {"ready": 3}
    assert state.reads == 3
    assert sum("kill switch re-read failed" in r.getMessage() for r in caplog.records) == 3


@pytest.mark.asyncio
async def test_a_failed_read_after_an_on_read_keeps_on_and_an_off_read_still_stops(reads, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)
    monkeypatch.setattr(job, "KILL_SWITCH_RECHECK_SECONDS", 0.0)
    _JobState([{"enabled": True}, RuntimeError("blip"), {"enabled": False}]).install(monkeypatch)
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert service.calls == [("u1", "p1"), ("u1", "p2")]
    assert out["counts"] == {"ready": 2, "switched_off": 1}


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t


@pytest.mark.asyncio
async def test_the_kill_switch_is_re_read_at_most_once_a_minute(reads, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)
    clock = _Clock()
    monkeypatch.setattr(job, "time", clock)
    state = _JobState([{"enabled": True}]).install(monkeypatch)

    def takes(seconds):
        def build():
            clock.t += seconds
            return "ready"
        return build

    # The run starts at t=1000: p1 checks at 1000 (fresh), p2 at 1031 (fresh), p3 at 1062 (re-read).
    out = await job.run_scheduled_digests(_NOW, service=_Service({"p1": takes(31), "p2": takes(31)}))
    assert out["counts"] == {"ready": 3}
    assert state.reads == 1


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.asyncio
async def test_builds_waiting_at_once_share_one_kill_switch_read(reads, monkeypatch, enabled):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 3)
    monkeypatch.setattr(job, "time", _Clock())         # the clock stands still at t=1000
    real_init = job._KillSwitch.__init__

    def aged_init(self):
        real_init(self)
        self._read_at -= 61   # already a minute old when the three builds check it at once

    monkeypatch.setattr(job._KillSwitch, "__init__", aged_init)
    reads_seen = []

    def slow_read(name):
        import time as real_time

        reads_seen.append(name)
        real_time.sleep(0.05)     # in the worker thread: the other builds wait on the lock
        return {"enabled": enabled}

    monkeypatch.setattr(notification_jobs, "scheduled_job_state", slow_read)
    service = _Service()
    out = await job.run_scheduled_digests(_NOW, service=service)
    assert len(reads_seen) == 1, "the builds that waited use the read that just finished"
    if enabled:
        assert len(service.calls) == 3 and out["counts"] == {"ready": 3}
    else:
        assert service.calls == [] and out["counts"] == {"switched_off": 3}


@pytest.mark.asyncio
async def test_a_quick_run_never_re_reads_the_kill_switch(reads, monkeypatch):
    state = _JobState([{"enabled": False}]).install(monkeypatch)
    out = await job.run_scheduled_digests(_NOW, service=_Service())
    assert state.reads == 0 and out["counts"] == {"ready": 3}


# ── one wake ────────────────────────────────────────────────────────────────────────────────


class _Claims:
    def __init__(self, state=None, granted=True):
        self.state = {"enabled": True, "run_day": None} if state is None else state
        self.granted = granted
        self.results: list = []
        self.state_reads = 0

    def install(self, monkeypatch):
        def read_state(name):
            assert name == job.JOB_PORTFOLIO_DIGEST_WEEKLY
            self.state_reads += 1
            return self.state

        @asynccontextmanager
        async def claimed(name, *, timezone_name, stale_seconds):
            assert name == job.JOB_PORTFOLIO_DIGEST_WEEKLY
            assert timezone_name == "America/New_York" and stale_seconds == job.STALE_SECONDS
            if not self.granted:
                yield None
                return
            result = notification_jobs.ScheduledJobResult()
            yield result
            self.results.append(result)

        monkeypatch.setattr(notification_jobs, "scheduled_job_state", read_state)
        monkeypatch.setattr(notification_jobs, "claimed_scheduled_job", claimed)
        return self


def _run(ok=True, items=1):
    calls: list = []

    async def run(now):
        calls.append(now)
        return {"ok": ok, "items": items, "failures": [] if ok else ["p1: unavailable"]}

    run.calls = calls
    return run


@pytest.mark.asyncio
async def test_a_switched_off_wake_does_no_io(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", False)
    claims = _Claims().install(monkeypatch)
    run = _run()
    assert await job.tick(_NOW, run=run, counter={}) is None
    assert claims.state_reads == 0 and run.calls == []


@pytest.mark.asyncio
async def test_not_due_does_no_io(monkeypatch):
    claims = _Claims().install(monkeypatch)
    run = _run()
    assert await job.tick(datetime(2026, 12, 11, 20, 0, tzinfo=UTC), run=run, counter={}) is None
    assert claims.state_reads == 0 and run.calls == []


@pytest.mark.asyncio
async def test_a_successful_run_ends_the_day(monkeypatch):
    claims = _Claims().install(monkeypatch)
    run = _run(ok=True, items=7)
    assert await job.tick(_NOW, run=run, counter={}) is None
    assert run.calls == [_NOW]
    assert claims.results[0].success is True and claims.results[0].items == 7


@pytest.mark.asyncio
async def test_a_failed_run_is_retried_in_two_hours_at_most_three_times(monkeypatch):
    claims = _Claims().install(monkeypatch)
    run = _run(ok=False)
    counter: dict = {}
    assert await job.tick(_NOW, run=run, counter=counter) == _TO_NINE
    assert await job.tick(_NOW, run=run, counter=counter) == _TO_NINE
    assert await job.tick(_NOW, run=run, counter=counter) is None     # the third gives up
    assert await job.tick(_NOW, run=run, counter=counter) is None     # no fourth attempt
    assert len(run.calls) == 3
    assert all(r.success is False and "p1: unavailable" in r.error for r in claims.results)


@pytest.mark.asyncio
async def test_the_kill_switch_skips(monkeypatch):
    _Claims(state={"enabled": False}).install(monkeypatch)
    run = _run()
    assert await job.tick(_NOW, run=run, counter={}) is None and run.calls == []


@pytest.mark.asyncio
async def test_an_unreadable_job_row_fails_closed(monkeypatch):
    claims = _Claims().install(monkeypatch)
    claims.state = None
    run = _run()
    assert await job.tick(_NOW, run=run, counter={}) == job.RETRY_SECONDS and run.calls == []


@pytest.mark.asyncio
async def test_a_day_already_run_is_not_run_again(monkeypatch):
    _Claims(state={"enabled": True, "run_day": "2026-12-12"}).install(monkeypatch)
    run = _run()
    assert await job.tick(_NOW, run=run, counter={}) is None and run.calls == []


@pytest.mark.asyncio
async def test_a_claim_held_elsewhere_waits(monkeypatch):
    _Claims(granted=False).install(monkeypatch)
    run = _run()
    counter: dict = {}
    assert await job.tick(_NOW, run=run, counter=counter) == job.RETRY_SECONDS
    assert run.calls == [] and counter == {}, "an attempt is only counted when it ran"


@pytest.mark.asyncio
async def test_the_backstop_ends_a_run_that_never_finishes(monkeypatch):
    claims = _Claims().install(monkeypatch)
    monkeypatch.setattr(job, "RUN_BACKSTOP_SECONDS", 0.05)

    async def hang(now):
        await asyncio.sleep(10)

    assert await job.tick(_NOW, run=hang, counter={}) == _TO_NINE
    assert claims.results[0].success is False and "backstop" in claims.results[0].error


def _run_taking(clock, seconds, ok=False):
    """A run that moves the job's monotonic clock on by `seconds` (it "took" that long)."""
    calls: list = []

    async def run(now):
        calls.append(now)
        clock.t += seconds
        return {"ok": ok, "items": 0, "failures": [] if ok else ["p1: unavailable"]}

    run.calls = calls
    return run


@pytest.mark.parametrize("woke,took,expected", [
    (_et(2026, 12, 12, 7), 40 * 60, 80 * 60),          # ended 07:40 → 09:00
    (_et(2026, 12, 12, 9), 30 * 60, 90 * 60),          # ended 09:30 → 11:00
    (_et(2026, 12, 12, 7, 5), 0, 115 * 60),            # 07:05 → 09:00, never 2 h after the end
    (_et(2026, 10, 31, 7), 40 * 60, 80 * 60),          # EDT Saturday
    (_et(2027, 3, 13, 9), 30 * 60, 90 * 60),           # EST Saturday before DST starts
])
@pytest.mark.asyncio
async def test_a_failed_run_retries_at_the_next_fixed_slot_after_it_ended(monkeypatch, woke, took, expected):
    clock = _Clock()
    monkeypatch.setattr(job, "time", clock)
    claims = _Claims().install(monkeypatch)
    assert await job.tick(woke, run=_run_taking(clock, took), counter={}) == expected
    assert claims.results[0].success is False


@pytest.mark.asyncio
async def test_a_failed_run_ending_after_the_last_slot_waits_for_next_saturday(monkeypatch, caplog):
    clock = _Clock()
    monkeypatch.setattr(job, "time", clock)
    _Claims().install(monkeypatch)
    caplog.set_level(logging.ERROR, logger=job.__name__)
    # The first attempt of a process (a deploy at 11:00): it ends 11:30, no slot is left.
    assert await job.tick(_et(2026, 12, 12, 11), run=_run_taking(clock, 30 * 60), counter={}) is None
    assert any("no retry is left" in r.getMessage() and "12:00" in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("woke,expected", [
    (_et(2026, 12, 12, 7), 7200.0), (_et(2026, 12, 12, 9, 30), 5400.0), (_et(2026, 12, 12, 11, 5), None),
])
@pytest.mark.asyncio
async def test_an_unreadable_job_row_waits_for_the_next_slot(monkeypatch, woke, expected):
    claims = _Claims().install(monkeypatch)
    claims.state = None
    run = _run()
    assert await job.tick(woke, run=run, counter={}) == expected and run.calls == []


@pytest.mark.parametrize("woke,expected", [
    (_et(2026, 12, 12, 7, 30), 5400.0), (_et(2026, 12, 12, 12), None),
])
@pytest.mark.asyncio
async def test_a_claim_held_elsewhere_waits_for_the_next_slot(monkeypatch, woke, expected):
    _Claims(granted=False).install(monkeypatch)
    run = _run()
    assert await job.tick(woke, run=run, counter={}) == expected and run.calls == []


@pytest.mark.asyncio
async def test_a_restart_late_in_the_window_still_runs_but_not_after_it(monkeypatch):
    claims = _Claims().install(monkeypatch)
    run = _run(ok=True)
    assert await job.tick(_et(2026, 12, 12, 11, 30), run=run, counter={}) is None
    assert len(run.calls) == 1
    late = _run(ok=True)
    assert await job.tick(_et(2026, 12, 12, 12), run=late, counter={}) is None
    assert late.calls == [] and claims.state_reads == 1, "noon ET is past the window: no I/O"


@pytest.mark.parametrize("items", [True, -1, 2.5, "3", None])
@pytest.mark.asyncio
async def test_a_malformed_items_count_is_recorded_as_zero(monkeypatch, items):
    claims = _Claims().install(monkeypatch)
    assert await job.tick(_NOW, run=_run(ok=True, items=items), counter={}) is None
    assert claims.results[0].items == 0 and claims.results[0].success is True


# ── the record ──────────────────────────────────────────────────────────────────────────────


class _Table:
    def __init__(self, log, fail):
        self.log, self.fail = log, fail

    def upsert(self, row, on_conflict=None):
        self.log.append(("upsert", dict(row), on_conflict))
        return self

    def delete(self):
        self.log.append(("delete",))
        return self

    def eq(self, col, val):
        self.log.append(("eq", col, val))
        return self

    def execute(self):
        if self.fail:
            raise RuntimeError("supabase down")
        return SimpleNamespace(data=[])


@pytest.fixture
def table(monkeypatch):
    state = SimpleNamespace(log=[], fail=False, names=[])

    def sb():
        return SimpleNamespace(table=lambda name: (state.names.append(name), _Table(state.log, state.fail))[1])

    monkeypatch.setattr(job, "_sb", sb)
    return state


@pytest.mark.asyncio
async def test_on_upserts_the_version_and_never_resets_when_it_was_first_turned_on(table):
    await job.record_on("u1", 5)
    assert table.names == ["portfolio_digest_schedule"]
    op, row, conflict = table.log[0]
    assert op == "upsert" and conflict == "user_id"
    assert row["user_id"] == "u1" and row["consent_version"] == 5 and "updated_at" in row
    assert "enabled_at" not in row


@pytest.mark.asyncio
async def test_off_deletes_the_accounts_row_only(table):
    await job.record_off("u1")
    assert table.log == [("delete",), ("eq", "user_id", "u1")]


@pytest.mark.parametrize("call", [lambda: job.record_on("u1", 5), lambda: job.record_off("u1")])
@pytest.mark.asyncio
async def test_a_failed_write_raises_the_typed_error(table, call):
    table.fail = True
    with pytest.raises(job.PortfolioDigestScheduleError):
        await call()


# ── hardening: the reads, odd inputs, the logs, the production defaults, the loop ───────────


class _Query:
    """A PostgREST builder over an in-memory table: select / order / range / in_ / execute."""

    def __init__(self, db, name):
        self.db, self.name = db, name
        self.filters: list = []
        self.window = None
        self.ordered = None

    def select(self, cols):
        self.db.selects.append((self.name, cols))
        return self

    def order(self, col):
        self.ordered = col
        return self

    def in_(self, col, values):
        self.db.in_sizes.append((self.name, len(values)))
        self.filters.append((col, set(values)))
        return self

    def range(self, a, b):
        self.window = (a, b)
        return self

    def execute(self):
        if self.db.fail == self.name:
            raise RuntimeError(f"{self.name} down")
        rows = [r for r in self.db.tables[self.name]
                if all(r.get(c) in vals for c, vals in self.filters)]
        if self.ordered:
            rows.sort(key=lambda r: str(r.get(self.ordered)))
        if self.window:
            rows = rows[self.window[0]:self.window[1] + 1]
        self.db.pages.append((self.name, len(rows)))
        return SimpleNamespace(data=rows)


@pytest.fixture
def db(monkeypatch):
    state = SimpleNamespace(tables={}, selects=[], in_sizes=[], pages=[], fail=None)
    monkeypatch.setattr(job, "_sb", lambda: SimpleNamespace(table=lambda n: _Query(state, n)))
    monkeypatch.setattr(job, "READ_PAGE", 3)
    monkeypatch.setattr(job, "IN_CHUNK", 2)
    return state


@pytest.mark.asyncio
async def test_the_records_read_pages_to_the_end(db):
    db.tables["portfolio_digest_schedule"] = [{"user_id": f"u{i}", "consent_version": 5} for i in range(7)]
    rows = await job._read_records()
    assert sorted(r["user_id"] for r in rows) == [f"u{i}" for i in range(7)]
    assert db.pages == [("portfolio_digest_schedule", 3)] * 2 + [("portfolio_digest_schedule", 1)]
    assert db.selects[0] == ("portfolio_digest_schedule", "user_id,consent_version")


@pytest.mark.asyncio
async def test_an_exact_page_multiple_reads_one_empty_page_and_stops(db):
    db.tables["portfolio_digest_schedule"] = [{"user_id": f"u{i}", "consent_version": 5} for i in range(6)]
    assert len(await job._read_records()) == 6
    assert [n for _, n in db.pages] == [3, 3, 0]


@pytest.mark.asyncio
async def test_tiers_are_read_in_chunks_and_keep_only_named_rows(db):
    db.tables["users"] = [{"id": "a", "tier": "pro"}, {"id": "b", "tier": "premium"},
                          {"id": "c", "tier": "free"}, {"id": 5, "tier": "pro"}]
    tiers = await job._read_tiers(["a", "b", "c"])
    assert tiers == {"a": "pro", "b": "premium", "c": "free"}
    assert db.in_sizes == [("users", 2), ("users", 1)]
    assert await job._read_tiers([]) == {} and db.in_sizes == [("users", 2), ("users", 1)]


@pytest.mark.asyncio
async def test_portfolios_are_read_per_chunk_and_paged_within_it(db):
    db.tables["portfolios"] = (
        [{"id": f"pa{i}", "user_id": "a", "sort_order": i} for i in range(4)]
        + [{"id": "pb0", "user_id": "b", "sort_order": 0}, {"id": "pc0", "user_id": "c", "sort_order": 0}]
    )
    rows = await job._read_portfolios(["a", "b", "c"])
    assert sorted(r["id"] for r in rows) == ["pa0", "pa1", "pa2", "pa3", "pb0", "pc0"]
    # chunk [a, b]: 5 rows → pages 3, 2; chunk [c]: 1 row → one page
    assert [n for _, n in db.pages] == [3, 2, 1]


@pytest.mark.asyncio
async def test_no_records_reads_no_plans_and_no_portfolios(reads):
    reads.records = []
    out = await job.run_scheduled_digests(_NOW, service=_Service())
    assert reads.calls == ["records"] and out["ok"] is True


@pytest.mark.asyncio
async def test_only_well_formed_ids_reach_the_plan_read(reads):
    reads.records = [{"user_id": "u1", "consent_version": 5}, {"user_id": 7, "consent_version": 5},
                     "junk", {"user_id": None}]
    await job.run_scheduled_digests(_NOW, service=_Service())
    assert ("tiers", ("u1",)) in reads.calls


@pytest.mark.asyncio
async def test_nobody_eligible_reads_no_portfolios(reads):
    reads.tiers = {"u1": "free", "u2": "free"}
    service = _Service()
    await job.run_scheduled_digests(_NOW, service=service)
    assert not any(isinstance(c, tuple) and c[0] == "portfolios" for c in reads.calls)
    assert service.calls == []


def test_a_bool_version_is_never_a_version():
    users, skipped = job.eligible_users([{"user_id": "u", "consent_version": True}], {"u": "pro"}, 1)
    assert users == [] and skipped["permission_old"] == 1


def test_a_non_string_account_id_is_malformed():
    users, skipped = job.eligible_users([{"user_id": 123, "consent_version": 5}], {123: "pro"}, 5)
    assert users == [] and skipped == {"permission_old": 0, "plan": 0, "malformed": 1}


def test_a_non_string_portfolio_id_is_skipped():
    planned, dropped = job.plan_builds(["u"], [{"id": 7, "user_id": "u"}, {"id": "p", "user_id": "u"}], 10)
    assert planned == [("u", "p")] and dropped == []


def test_an_order_that_is_not_an_int_reads_as_zero():
    rows = [{"id": "p3", "user_id": "u", "sort_order": 1},
            {"id": "p4", "user_id": "u", "sort_order": True},
            {"id": "p5", "user_id": "u", "sort_order": "2"}]
    planned, _ = job.plan_builds(["u"], rows, 10)
    assert planned == [("u", "p4"), ("u", "p5"), ("u", "p3")]


@pytest.mark.asyncio
async def test_a_build_with_no_readable_status_is_an_error(reads):
    out = await job.run_scheduled_digests(_NOW, service=_Service({"p2": lambda: None}))
    assert out["ok"] is False and "p2: error" in out["failures"]


@pytest.mark.asyncio
async def test_without_a_service_the_shared_one_is_used(reads, monkeypatch):
    from app.services import portfolio_digest_service as svc

    shared = _Service()
    monkeypatch.setattr(svc, "get_portfolio_digest_service", lambda: shared)
    await job.run_scheduled_digests(_NOW)
    assert len(shared.calls) == 3


@pytest.mark.asyncio
async def test_a_build_that_raises_past_its_guard_is_a_retried_error(reads, monkeypatch):
    async def boom(service, user_id, portfolio_id, gate):
        raise RuntimeError("escaped")

    monkeypatch.setattr(job, "_build_one", boom)
    out = await job.run_scheduled_digests(_NOW, service=_Service())
    assert out["ok"] is False and out["counts"] == {"error": 3}


@pytest.mark.asyncio
async def test_a_cancelled_build_cancels_the_run(reads, monkeypatch):
    async def cancelled(service, user_id, portfolio_id, gate):
        raise asyncio.CancelledError()

    monkeypatch.setattr(job, "_build_one", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await job.run_scheduled_digests(_NOW, service=_Service())


@pytest.mark.asyncio
async def test_the_run_logs_one_honest_summary_line(reads, caplog):
    caplog.set_level(logging.INFO, logger=job.__name__)
    await job.run_scheduled_digests(_NOW, service=_Service())
    lines = [r.getMessage() for r in caplog.records]
    assert any("run ok:" in m for m in lines)
    assert not any("unexpected outcome" in m or "past the per-run ceiling" in m for m in lines)
    caplog.clear()
    await job.run_scheduled_digests(_NOW, service=_Service({"p1": "unavailable"}))
    assert any("run with failures:" in m for m in (r.getMessage() for r in caplog.records))


@pytest.mark.asyncio
async def test_a_mid_run_switch_off_is_not_an_unexpected_outcome(reads, monkeypatch, caplog):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1)
    caplog.set_level(logging.ERROR, logger=job.__name__)

    def off():
        monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_ENABLED", False)
        return "ready"

    await job.run_scheduled_digests(_NOW, service=_Service({"p1": off}))
    assert not any("unexpected outcome" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_timeout_raised_inside_the_run_is_not_the_backstop():
    async def inner(now):
        raise TimeoutError("an upstream timeout")

    with pytest.raises(TimeoutError):
        await job._bounded_run(inner, _NOW)


class _NoOffset(tzinfo):
    def utcoffset(self, dt):
        return None


def test_a_clock_whose_zone_has_no_offset_is_refused():
    with pytest.raises(ValueError):
        job.next_run(datetime(2026, 12, 12, 12, 0, tzinfo=_NoOffset()))


@pytest.mark.asyncio
async def test_a_tick_refuses_a_clock_without_an_offset():
    for bad in (datetime(2026, 12, 12, 12, 0), datetime(2026, 12, 12, 12, 0, tzinfo=_NoOffset())):
        with pytest.raises(ValueError):
            await job.tick(bad, run=_run(), counter={})


def test_old_days_leave_the_attempt_counter():
    counter = {date(2026, 12, 5): 3, date(2026, 12, 12): 1}
    assert job._attempts_left(counter, date(2026, 12, 12)) == job.MAX_ATTEMPTS_PER_DAY - 1
    assert counter == {date(2026, 12, 12): 1}


@pytest.mark.asyncio
async def test_switched_off_is_logged_once_not_every_wake(monkeypatch, caplog):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_SCHEDULE_ENABLED", False)
    caplog.set_level(logging.INFO, logger=job.__name__)
    for _ in range(3):
        await job.tick(_NOW, run=_run(), counter={})
    assert sum("job idles" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_the_production_defaults_count_attempts_and_run_the_real_job(monkeypatch):
    claims = _Claims().install(monkeypatch)
    calls: list = []

    async def fake_run(now):
        calls.append(now)
        return {"ok": False, "items": 0, "failures": ["p1: unavailable"]}

    monkeypatch.setattr(job, "run_scheduled_digests", fake_run)
    monkeypatch.setattr(job, "_attempts", {})
    assert await job.tick(_NOW) == _TO_NINE
    assert calls == [_NOW] and job._attempts == {date(2026, 12, 12): 1}
    assert claims.results[0].success is False


@pytest.mark.parametrize("summary,error", [
    (None, "no summary"),
    ({"ok": False, "items": 0, "failures": []}, "no summary"),
    ({"ok": False, "items": 0, "failures": "boom"}, "no summary"),
    ({"ok": False, "items": 0}, "no summary"),
])
@pytest.mark.asyncio
async def test_a_failed_run_without_a_readable_reason_still_says_so(monkeypatch, summary, error):
    claims = _Claims().install(monkeypatch)

    async def run(now):
        return summary

    assert await job.tick(_NOW, run=run, counter={}) == _TO_NINE
    assert claims.results[0].success is False and claims.results[0].error == error
    assert claims.results[0].items == 0


@pytest.mark.asyncio
async def test_a_successful_run_records_no_error(monkeypatch):
    claims = _Claims().install(monkeypatch)
    await job.tick(_NOW, run=_run(ok=True, items=2), counter={})
    assert claims.results[0].error is None


@pytest.mark.asyncio
async def test_the_loop_waits_for_boot_then_sleeps_until_saturday_or_retries(monkeypatch):
    sleeps: list = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 4:
            raise asyncio.CancelledError()

    answers = iter([None, RuntimeError("bad wake"), 120.0])

    async def fake_tick(now):
        a = next(answers)
        if isinstance(a, BaseException):
            raise a
        return a

    monkeypatch.setattr(job, "asyncio", SimpleNamespace(sleep=fake_sleep, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(job, "tick", fake_tick)
    # Saturday 07:40 ET: "until Saturday" is the idle cap; a failed wake waits for the 09:00 slot.
    monkeypatch.setattr(job, "_utc_now", lambda: _et(2026, 12, 12, 7, 40))
    with pytest.raises(asyncio.CancelledError):
        await job.run_portfolio_digest_schedule_loop()
    assert sleeps[0] == job.BOOT_DELAY_SECONDS
    assert sleeps[1] == job.MAX_IDLE_SLEEP_SECONDS
    assert sleeps[2] == 80 * 60
    assert sleeps[3] == 120.0


@pytest.mark.asyncio
async def test_a_failed_wake_after_the_last_slot_idles_until_saturday(monkeypatch):
    sleeps: list = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError()

    async def bad_tick(now):
        raise RuntimeError("bad wake")

    monkeypatch.setattr(job, "asyncio", SimpleNamespace(sleep=fake_sleep, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(job, "tick", bad_tick)
    monkeypatch.setattr(job, "_utc_now", lambda: _et(2026, 12, 12, 11, 30))  # Sat 11:30 ET
    with pytest.raises(asyncio.CancelledError):
        await job.run_portfolio_digest_schedule_loop()
    assert sleeps[1] == job.MAX_IDLE_SLEEP_SECONDS, "no slot left: idle toward next Saturday"


@pytest.mark.parametrize("read,args", [("_read_records", ()), ("_read_tiers", (["a"],)),
                                       ("_read_portfolios", (["a"],))])
@pytest.mark.asyncio
async def test_a_page_with_no_data_reads_as_empty(monkeypatch, read, args):
    async def none_data(query):
        return SimpleNamespace(data=None)

    monkeypatch.setattr(job, "_sb", lambda: SimpleNamespace(table=lambda n: _Query(SimpleNamespace(
        tables={}, selects=[], in_sizes=[], pages=[], fail=None), n)))
    monkeypatch.setattr(job, "sb_exec", none_data)
    result = await getattr(job, read)(*args)
    assert result in ([], {})


@pytest.mark.asyncio
async def test_junk_plan_rows_are_dropped(monkeypatch):
    async def junk(query):
        return SimpleNamespace(data=["junk", {"id": 5, "tier": "pro"}, {"id": "a", "tier": "pro"}])

    monkeypatch.setattr(job, "_sb", lambda: SimpleNamespace(table=lambda n: _Query(SimpleNamespace(
        tables={}, selects=[], in_sizes=[], pages=[], fail=None), n)))
    monkeypatch.setattr(job, "sb_exec", junk)
    assert await job._read_tiers(["a"]) == {"a": "pro"}


def test_a_claim_a_dead_process_kept_is_stale_by_the_next_slot():
    """2026-12-14 check: with stale == the slot spacing, a 07:00 claim never released (killed
    mid-run, or its finish write failed) was stale at 09:00 only by luck of the two wakes'
    delays, so a retry could be lost. backstop < stale < slot spacing, strictly."""
    assert job.RUN_BACKSTOP_SECONDS < job.STALE_SECONDS < job.RETRY_SECONDS


def test_past_the_ceiling_the_cut_falls_on_different_accounts_each_week():
    """2026-12-14 check: ordered by id, the same accounts were cut every Saturday. With the run's
    date as `shuffle`, one Saturday's attempts agree, the cut moves between weeks, and each
    account's portfolios stay together, in its own order."""
    users = [f"u{i:02d}" for i in range(40)]
    portfolios = [{"id": f"{u}-p{k}", "user_id": u, "sort_order": 1 - k} for u in users for k in (0, 1)]
    plans = {day: job.plan_builds(users, portfolios, 20, shuffle=day)
             for day in ("2026-12-12", "2026-12-19", "2026-12-26")}
    assert job.plan_builds(users, portfolios, 20, shuffle="2026-12-12") == plans["2026-12-12"]
    cut = {day: {u for u, _ in dropped} for day, (_, dropped) in plans.items()}
    assert cut["2026-12-12"] != cut["2026-12-19"] != cut["2026-12-26"]
    always = set.intersection(*cut.values())
    assert len(always) < 20, "the shuffle must move the cut"
    for planned, dropped in plans.values():
        pairs = planned + dropped
        assert len(pairs) == 80 and len(set(pairs)) == 80
        for u in users:
            mine = [p for uu, p in pairs if uu == u]
            assert mine == [f"{u}-p1", f"{u}-p0"], "an account's own order (sort_order) is kept"
            first = pairs.index((u, mine[0]))
            assert pairs[first + 1] == (u, mine[1]), "an account's portfolios stay together"
    # No shuffle, or nothing cut: the plain order by id.
    planned, _ = job.plan_builds(users, portfolios, 4)
    assert [u for u, _ in planned] == ["u00", "u00", "u01", "u01"]
    planned, dropped = job.plan_builds(users, portfolios, 80, shuffle="2026-12-12")
    assert dropped == [] and [u for u, _ in planned[:4]] == ["u00", "u00", "u01", "u01"]


@pytest.mark.asyncio
async def test_the_run_shuffles_by_its_own_saturday(monkeypatch):
    seen = {}

    def spy(users, portfolios, ceiling, *, shuffle=None):
        seen["shuffle"] = shuffle
        return [], []

    monkeypatch.setattr(job, "plan_builds", spy)
    monkeypatch.setattr(job, "switches_on", lambda: True)

    async def records():
        return [{"user_id": "u1", "consent_version": 5}]

    async def tiers(ids):
        return {"u1": "pro"}

    async def portfolios(ids):
        return []

    monkeypatch.setattr(job, "_read_records", records)
    monkeypatch.setattr(job, "_read_tiers", tiers)
    monkeypatch.setattr(job, "_read_portfolios", portfolios)
    await job.run_scheduled_digests(_et(2026, 12, 12, 9, 5), service=object())
    assert seen["shuffle"] == "2026-12-12"
