"""A new Trillion-Dollar Club company: the Telegram question (Add / Skip), the taps, the 3-day
cadence, the CIK lookup and the automatic stake-search settings (owner, 2026-12-18).

Why: Anthropic was discovered on 2026-11-23 and a member from 2026-12-03, and only a server log said so.

Hermetic: the stake suite's fake database and SEC, and a recorder instead of Telegram.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import settings
from app.integrations.sec_edgar import SECUnavailableException
from app.services.marketing import review_service as rs
from app.services.trillion_club import company_review as CR
from app.services.trillion_club import jobs, rules, stake_review
from app.services.trillion_club import scheduler as S
from app.services.trillion_club import stake_contracts as C
from app.services.trillion_club import stake_finder as SF
from app.services.trillion_club.stake_store import StakeStore
from app.services.trillion_club.store import TrillionClubStore
from tests import _trillion_club_stake_fakes as F
from tests import test_trillion_club_stake_backtest as B

NOW = datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)      # Friday 18:30 ET
MON = datetime(2026, 12, 21, 23, 30, tzinfo=timezone.utc)
OWNER = 42


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    out: List[Dict[str, Any]] = []
    monkeypatch.setattr(CR, "_asked", {})

    async def send(text, *, what, ctx, silent, board=None, reply_to=None):
        out.append({"text": text, "board": board, "silent": silent})
        return True, len(out)

    monkeypatch.setattr(stake_review, "_send", send)
    return out


def database(**ant: Any) -> F.FakeSupabase:
    """The real registry with Anthropic as the discovery left it: unpublished, a member."""
    fake = F.make_fake(include_stakes=False)
    fake.allow_company_updates = True
    fake.admin_update(F.COMPANIES, {"slug": "ant"}, {
        "published": False, "is_member": True, "member_since": "2026-12-03", "last_market_cap": 1.61e12,
        "last_cap_date": "2026-12-17", **ant})
    for slug in ("saudi-aramco", "samsung"):                    # no stale hand-kept value unless a test asks
        fake.admin_update(F.COMPANIES, {"slug": slug}, {"manual_cap_as_of": "2026-12-15"})
    return fake


def ask(fake, now=NOW):
    return asyncio.run(CR.notify_owner(now, store=TrillionClubStore(fake), stake_store=StakeStore(fake)))


def ant(fake):
    return next(r for r in fake.rows(F.COMPANIES) if r["slug"] == "ant")


# ── the question ────────────────────────────────────────────────────────────────────────


def test_a_new_member_is_asked_about_once_with_add_and_skip(sent):
    fake = database()
    assert ask(fake) == {"asked": ["ant"], "not_sent": [], "reminded": False}
    [m] = sent
    assert "Anthropic passed $1 trillion" in m["text"] and m["silent"] is False
    assert "ANT · about $1.61T on Dec 17 · in the club since Dec 3" in m["text"]
    assert "No stakes found in recent SEC filings yet." in m["text"]
    assert [b["callback_data"] for b in m["board"]["inline_keyboard"][0]] == ["tc:a:ant", "tc:s:ant"]


def test_it_is_asked_again_every_three_days_never_on_a_retry(sent):
    fake = database()
    for days, total in ((0, 1), (0, 1), (1, 1), (2, 1), (3, 2)):
        ask(fake, NOW + timedelta(days=days))
        assert len(sent) == total, days


@pytest.mark.parametrize("change", [
    {"published": True}, {"membership_mode": "force_out"}, {"is_member": False}, {"membership_mode": "force_in"},
])
def test_a_company_not_waiting_is_never_asked_about(sent, change):
    assert ask(database(**change))["asked"] == [] and sent == []


def test_a_message_that_was_not_sent_is_asked_at_the_next_run(monkeypatch, sent):
    async def down(*a, **k):
        return False, None

    good = stake_review._send
    monkeypatch.setattr(stake_review, "_send", down)
    fake = database()
    assert ask(fake)["not_sent"] == ["ant"]
    monkeypatch.setattr(stake_review, "_send", good)
    assert ask(fake)["asked"] == ["ant"] and len(sent) == 1


def test_the_stakes_on_file_are_counted(sent):
    c = next(x for x in CR._companies(asyncio.run(TrillionClubStore(database()).read_companies())) if x.slug == "ant")
    assert "3 stakes found (2 waiting for your Publish above)." in CR.question_text(c, live=1, proposed=2)
    assert "1 stake found." in CR.question_text(c, live=1, proposed=0)
    assert "could not be counted" in CR.question_text(c, live=None, proposed=None)


def test_stake_counts_that_cannot_be_read_never_stop_the_question(sent):
    broken = MagicMock(read_stakes=AsyncMock(side_effect=RuntimeError("down")))
    out = asyncio.run(CR.notify_owner(NOW, store=TrillionClubStore(database()), stake_store=broken))
    assert out["asked"] == ["ant"] and "could not be counted" in sent[0]["text"]


def test_a_company_with_no_market_value_or_cik_still_reads_well(sent):
    ask(database(last_market_cap=None, last_cap_date=None, member_since=None, ciks=[]))
    assert "None" not in sent[0]["text"] and "no SEC company number" in sent[0]["text"]


def test_a_naive_now_is_refused():
    with pytest.raises(ValueError):
        asyncio.run(CR.notify_owner(datetime(2026, 12, 18)))


# ── the hand-kept value reminder ────────────────────────────────────────────────────────


@pytest.mark.parametrize("age, says", [
    (34, None), (35, "leaves the app after"), (45, "leaves the app after"), (46, "hidden since"), (90, "hidden since")])
def test_the_reminder_starts_ten_days_before_a_hand_kept_value_expires(sent, age, says):
    day = MON.date() - timedelta(days=age)
    fake = database(published=True)
    fake.admin_update(F.COMPANIES, {"slug": "saudi-aramco"}, {"manual_cap_as_of": day.isoformat()})
    out = ask(fake, MON)
    assert out["reminded"] is (says is not None)
    assert (says in sent[0]["text"] and "Saudi Aramco" in sent[0]["text"]) if says else sent == []


def test_the_reminder_is_weekly(sent):
    fake = database(published=True)
    fake.admin_update(F.COMPANIES, {"slug": "saudi-aramco"}, {"manual_cap_as_of": "2026-09-24"})
    for k in range(0, 21, 3):                                   # seven 3-day runs over three weeks
        ask(fake, MON + timedelta(days=k))
    assert len(sent) == 3


# ── the taps ────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def tg(monkeypatch):
    calls = MagicMock(answer=AsyncMock(), edit=AsyncMock(), invalidate=MagicMock())
    monkeypatch.setattr(CR.telegram, "answer_callback_query", calls.answer)
    monkeypatch.setattr(CR.telegram, "edit_message_text", calls.edit)
    monkeypatch.setattr(jobs, "_invalidate_read_cache", calls.invalidate)
    return calls


def tap(fake, data, store=None):
    return asyncio.run(CR.handle_company_callback(
        cq_id="q", chat_id=OWNER, from_id=OWNER, message={"message_id": 9, "text": "🆕 Anthropic"}, data=data,
        now=NOW, store=store or TrillionClubStore(fake)))


def test_add_publishes_once_and_a_second_tap_changes_nothing(tg):
    fake = database()
    assert tap(fake, "tc:a:ant") is True
    row = ant(fake)
    assert (row["published"], str(row["reviewed_on"]), row["membership_mode"]) == (True, "2026-12-18", "auto")
    tg.invalidate.assert_called_once()
    assert "added to Home" in tg.edit.await_args.args[2]
    assert tg.edit.await_args.kwargs["reply_markup"] == {"inline_keyboard": []}
    assert tap(fake, "tc:a:ant") is False and tap(fake, "tc:s:ant") is False
    assert ant(fake)["membership_mode"] == "auto", "Skip on an added company changes nothing"
    assert tg.answer.await_count == 3


def test_skip_is_for_good(tg, sent):
    fake = database()
    assert tap(fake, "tc:s:ant") is True
    assert (ant(fake)["published"], ant(fake)["membership_mode"]) == (False, "force_out")
    assert tap(fake, "tc:a:ant") is False and ant(fake)["published"] is False
    assert ask(fake)["asked"] == []


@pytest.mark.parametrize("data", ["tc:", "tc:x:ant", "tc:a:", "tc:a:ANT", "tc:a:ant:1", "tc:a:" + "a" * 41, None, 7])
def test_bad_callback_data_decides_nothing_and_is_answered_once(tg, data):
    store = MagicMock(decide_company=AsyncMock())
    assert tap(None, data, store) is False
    store.decide_company.assert_not_awaited()
    assert tg.answer.await_count == 1


def test_an_unknown_company_is_answered_and_not_created(tg):
    fake = database()
    before = len(fake.rows(F.COMPANIES))
    assert tap(fake, "tc:a:gone") is False and len(fake.rows(F.COMPANIES)) == before
    assert "no longer in the list" in tg.answer.await_args.args[1]


def test_a_database_failure_keeps_the_buttons(tg):
    store = MagicMock(decide_company=AsyncMock(side_effect=RuntimeError("down")))
    assert tap(None, "tc:a:ant", store) is False
    assert tg.answer.await_args.args[1] == CR.TOAST_TRY_AGAIN
    tg.edit.assert_not_awaited()


def test_the_longest_slug_fits_telegrams_64_bytes():
    assert len(CR.callback_data("a", "a" * 40).encode()) <= 64
    with pytest.raises(ValueError):
        CR.callback_data("a", "Not A Slug")


def test_the_prefix_collides_with_no_other_button():
    assert rs.COMPANY_CALLBACK_PREFIX == CR.CALLBACK_PREFIX
    others = (rs.LEARN_CALLBACK_PREFIX, rs.STAKES_CALLBACK_PREFIX, rs.NEXT_CALLBACK_PREFIX)
    assert not any(p.startswith("tc:") or "tc:".startswith(p) for p in others)
    assert rs.parse_callback_data("tc:a:ant") is None


@pytest.mark.parametrize("sender, handled", [(OWNER, True), (OWNER + 1, False)])
def test_only_the_owner_reaches_the_company_review(monkeypatch, sender, handled):
    seen: List[str] = []

    async def spy(**kw):
        seen.append(kw["data"])
        return True

    monkeypatch.setattr(CR, "handle_company_callback", spy)
    monkeypatch.setattr(rs.telegram, "answer_callback_query", AsyncMock())
    monkeypatch.setattr(settings, "MARKETING_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(settings, "MARKETING_TELEGRAM_REVIEW_CHAT_ID", OWNER)
    monkeypatch.setattr(settings, "MARKETING_TELEGRAM_WEBHOOK_SECRET", "s" * 40)
    asyncio.run(rs.handle_update({"update_id": 1, "callback_query": {
        "id": "q", "from": {"id": sender}, "data": "tc:a:ant",
        "message": {"message_id": 9, "chat": {"id": sender, "type": "private"}, "text": "x"}}}))
    assert bool(seen) is handled


# ── the 3-day cadence ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("run_day, not_due", [
    ("2026-12-18", True), ("2026-12-17", True), ("2026-12-16", True), ("2026-12-15", False), (None, False),
    ("", False), ("garbage", False), ("2026-12-19", False), (date(2026, 12, 17), True)])
def test_a_job_is_due_three_days_after_its_last_success(run_day, not_due):
    assert S._not_due_yet({"run_day": run_day}, date(2026, 12, 18), rules.CHECK_EVERY_DAYS) is not_due


def test_every_day_still_means_once_a_day():
    today = date(2026, 12, 18)
    assert S._not_due_yet({"run_day": "2026-12-18"}, today, 1) and not S._not_due_yet({"run_day": "2026-12-17"}, today, 1)


@pytest.mark.parametrize("offset", range(7))
def test_any_three_day_run_pattern_holds_one_weekly_run_a_week_and_one_monthly_run_a_month(offset):
    days = [date(2026, 1, 5) + timedelta(days=offset + 3 * k) for k in range(121)]
    weeks: Dict[Any, int] = {}
    months: Dict[Any, int] = {}
    for d in days:
        weeks[d.isocalendar()[:2]] = weeks.get(d.isocalendar()[:2], 0) + SF._weekly_run(d)
        months[(d.year, d.month)] = months.get((d.year, d.month), 0) + SF._monthly_run(d)
    inner = sorted(weeks)[1:-1], sorted(months)[1:-1]
    assert {weeks[w] for w in inner[0]} == {1} and {months[m] for m in inner[1]} == {1}


def test_the_cadence_leaves_room_before_the_app_stops_trusting_membership():
    assert rules.CHECK_EVERY_DAYS + 3 <= 7 and jobs.STALE_ERROR_AFTER.days == rules.CHECK_EVERY_DAYS + 1


@pytest.mark.parametrize("finder_on, asks", [(True, 0), (False, 1)])
def test_the_morning_job_asks_only_while_the_stake_finder_is_off(monkeypatch, finder_on, asks):
    asked: List[datetime] = []

    async def notify(now):
        asked.append(now)

    async def tick(now, *, run, every_days, **kw):
        assert every_days == 3
        await run(now)

    monkeypatch.setattr(CR, "notify_owner", notify)
    monkeypatch.setattr(S, "_tick", tick)
    monkeypatch.setattr(jobs, "run_daily", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(settings, "TRILLION_CLUB_STAKE_FINDER_ENABLED", finder_on)
    asyncio.run(S._daily_tick(NOW))
    assert len(asked) == asks


def test_a_question_that_crashes_never_fails_a_finished_run(monkeypatch, caplog):
    monkeypatch.setattr(CR, "notify_owner", AsyncMock(side_effect=RuntimeError("x")))
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(S._then_ask(AsyncMock(return_value={"ok": True}))(NOW)) == {"ok": True}
    assert "asking the owner" in caplog.text


# ── automatic stake-search settings ─────────────────────────────────────────────────────


def company(**kw):
    return next(c for c in CR._companies(asyncio.run(TrillionClubStore(database(**kw)).read_companies()))
                if c.slug == "ant")


def test_settings_come_from_the_companys_own_cik_and_sec_name():
    cfg = SF.derive_config(company(), {"name": "Anthropic,  PBC"}, [])
    assert cfg.filer_ciks == ("0002130357",) or list(cfg.filer_ciks) == ["0002130357"]
    assert list(cfg.s2_aliases) == ["Anthropic, PBC"]


def test_a_one_word_name_gets_no_full_text_search():
    assert list(SF.derive_config(company(), {"name": "Anthropic"}, []).s2_aliases) == []


@pytest.mark.parametrize("subs", [None, {}, {"name": ""}, {"name": 7}, []])
def test_no_sec_name_means_no_settings(subs):
    with pytest.raises(ValueError):
        SF.derive_config(company(), subs, [])


def test_a_cik_of_another_member_is_refused():
    with pytest.raises(ValueError):
        SF.derive_config(company(), {"name": "Anthropic, PBC"}, ["0002130357"])


def _finder(monkeypatch, fake, sec, *, configs):
    for name, value in (("TRILLION_CLUB_JOBS_ENABLED", True), ("TRILLION_CLUB_STAKE_FINDER_ENABLED", True),
                        ("SEC_EDGAR_USER_AGENT", "Caydex test bot test@example.com"),
                        ("TRILLION_CLUB_STAKE_AUTO_TIERS", "13dg"), ("TRILLION_CLUB_STAKE_AUTO_SINCE", "2026-01-01")):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(SF, "_monotonic", lambda: 0.0)
    monkeypatch.setattr(jobs, "_invalidate_read_cache", lambda: None)
    return asyncio.run(SF.run_stakes(NOW, sec=sec, store=StakeStore(fake), notifier=B.FakeNotifier(),
                                     member_configs=configs, club_store=TrillionClubStore(fake)))


CIK, ISSUER = "0002130357", "0009000001"


def _only_ant():
    fake = database()
    for r in fake.rows(F.COMPANIES):
        if r["slug"] != "ant":
            fake.admin_update(F.COMPANIES, {"slug": r["slug"]}, {"is_member": False, "membership_mode": "force_out"})
    return fake


def test_a_waiting_company_is_searched_and_its_own_13g_is_a_proposal_never_published(monkeypatch):
    fake, sec = _only_ant(), B.FakeSEC()
    sec.set_submissions(CIK, B.empty_submissions(CIK, "Anthropic, PBC", ["ANT"], ["Nasdaq"]))
    sec.set_submissions(ISSUER, B.empty_submissions(ISSUER, "Acme Robotics, Inc.", ["ACME"], ["Nasdaq"]))
    acc = "0002130357-26-000901"
    B.add_filing(sec.submissions_of(CIK), acc, "SCHEDULE 13G", "2026-12-10")
    from tests.test_trillion_club_stake_flow import ACME_CUSIP

    sec.set_document(acc, "primary_doc.xml", B.synthetic_13g(
        filer_cik=CIK, issuer_cik=ISSUER, issuer_name="Acme Robotics, Inc.", cusip=ACME_CUSIP,
        class_title="Common Stock, par value $0.001 per share", event="12/01/2026",
        persons=[("Anthropic, PBC", "CO", "5000000", "9.1")], submission="SCHEDULE 13G", five_or_less=None, comments=""))
    _finder(monkeypatch, fake, sec, configs={})
    [f] = fake.rows(F.FINDINGS)
    assert (f["company_slug"], f["outcome"], f["status"]) == ("ant", C.OUTCOME_PROPOSAL, C.STATUS_PROPOSED)
    assert f["reason"] == "tier_off" and all(not r["published"] for r in fake.rows(F.STAKES))


def test_settings_that_cannot_be_read_fail_the_run_so_it_is_retried(monkeypatch):
    sec = B.FakeSEC()
    sec.fail["get_submissions"] = [SECUnavailableException("503")]
    summary = _finder(monkeypatch, _only_ant(), sec, configs={})
    assert summary["ok"] is False and any("ant" in f for f in summary["failures"])


def test_jpmorgan_never_gets_automatic_settings(monkeypatch):
    fake, sec = _only_ant(), B.FakeSEC()
    fake.admin_update(F.COMPANIES, {"slug": "ant"}, {"is_member": False})
    fake.admin_update(F.COMPANIES, {"slug": "jpmorgan"}, {"is_member": True, "membership_mode": "auto", "published": True})
    _finder(monkeypatch, fake, sec, configs={})
    assert sec.calls == []


# ── the CIK of a discovered company ─────────────────────────────────────────────────────


def _identify(profile, *rows):
    companies = CR._companies(list(rows))
    fmp = MagicMock(get_company_profile=AsyncMock(side_effect=profile if isinstance(profile, Exception) else None,
                                                  return_value=profile))
    store = MagicMock(set_found_cik=AsyncMock(return_value=True))
    summary: Dict[str, Any] = {"items": 0}
    asyncio.run(jobs._identify_stage(companies, fmp, store, summary))
    return store.set_found_cik, fmp.get_company_profile


def _found(**kw):
    return {**ant(database(ciks=[])), **kw}


@pytest.mark.parametrize("cik", ["0002130357", "2130357", 2130357])
def test_a_found_company_gets_its_cik(cik):
    set_cik, _ = _identify({"symbol": "ANT", "cik": cik}, _found())
    set_cik.assert_awaited_once_with("ant", "0002130357")


@pytest.mark.parametrize("profile", [
    {}, None, {"symbol": "ANT"}, {"symbol": "ANT", "cik": ""}, {"symbol": "ANT", "cik": "0"},
    {"symbol": "ANT", "cik": True}, {"symbol": "ANTX", "cik": "2130357"}, {"symbol": "ANT", "cik": "12345678901"},
    RuntimeError("FMP down")])
def test_an_unusable_profile_changes_nothing_and_never_raises(profile):
    set_cik, _ = _identify(profile, _found())
    set_cik.assert_not_awaited()


@pytest.mark.parametrize("kw", [{"published": True}, {"ciks": ["0002130357"]}, {"membership_mode": "force_out"},
                                {"is_member": False, "closes_at_or_above": 0}])
def test_only_an_unpublished_auto_company_near_the_line_costs_a_call(kw):
    _, profile = _identify({"symbol": "ANT", "cik": "2130357"}, _found(**kw))
    profile.assert_not_awaited()


def test_a_cik_already_in_the_registry_is_not_given_to_a_second_company():
    other = next(r for r in database().rows(F.COMPANIES) if r["slug"] == "nvidia")
    set_cik, _ = _identify({"symbol": "ANT", "cik": "1045810"}, _found(), other)
    set_cik.assert_not_awaited()


def test_the_cik_write_is_limited_to_an_unpublished_row_with_none():
    db = MagicMock()
    q = db.table.return_value.update.return_value
    q.eq.return_value = q
    q.execute.return_value = MagicMock(data=[{"slug": "ant"}])
    assert asyncio.run(TrillionClubStore(db).set_found_cik("ant", "0002130357")) is True
    db.table.return_value.update.assert_called_once_with({"ciks": ["0002130357"]})
    assert [c.args for c in q.eq.call_args_list] == [("slug", "ant"), ("published", False), ("ciks", "{}")]
    with pytest.raises(ValueError):
        asyncio.run(TrillionClubStore(db).set_found_cik("ant", "213"))
