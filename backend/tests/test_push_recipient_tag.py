"""Every alert push names the account it was sent to, and that name never reaches a log (2026-12-22).

Why: this phone's device row can outlive its account's session here. A detach needs a live
credential, and some session ends send none; the device-token DELETE is scoped by user id AND
token, so the previous account's alerts can keep arriving while the next account is signed in. The app used to
GUESS whose a tapped push was (auth.md §7). Now the server says it: `_deliver`, the only alert send
there is, adds `recipient_tag` = `push_recipient_tag(user_id)` to every payload, last, so no route
can carry another account's tag over it. The app recomputes the tag from the signed-in profile's
id (`PushRecipientTag` in frontend/ios/ios/Models/NotificationModels.swift, executed against this
derivation by tests/test_ios_push_recipient_tag.py) and opens a push only inside its account.

The tag is a digest of the account id, never the id: the payload passes through Apple. It is not
a secret either (whoever holds an id can compute its tag), but it names an account, so it is never
logged: `log_redaction` blanks the key in a Sentry frame (tests/test_log_redaction.py).

Category 1 (pure): no network, no Supabase.
"""

from __future__ import annotations

import ast
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.services import quiet_hours as qh
from app.services.notification_kinds import (
    KIND_EARNINGS_LIVE,
    KIND_EARNINGS_RESULT,
    KIND_TICKER_MOVE,
    NOTIFICATION_KINDS,
    get_kind,
)
from app.services.notification_senders import earnings_live_sender
from app.services.push_dispatch_service import (
    RECIPIENT_TAG_KEY,
    Decision,
    PushNotDelivered,
    push_recipient_tag,
)
from app.services.push_service import PushOutcome
from test_notification_dispatch import NOON_ET, _FakePush, _recipient, _svc, _wire

_APP = Path(__file__).resolve().parents[1] / "app"

# Known answers, computed with plain hashlib (sha256 over the domain + the normalized id, first
# 32 hex). A build in the field compares against exactly this derivation.
_ID = "3f6c2b8e-6d1a-4c55-9a8e-2f1b7d0c9e41"
_TAG = "056330bfb1c7a4b765008f0e497f3652"
_OTHER = "a1b2c3d4-0000-4000-8000-00000000beef"
_OTHER_TAG = "1d68952f69de42421a743e54306d91ea"


def _never(*args, **kwargs):
    raise AssertionError("this row must not reach that step")


def _always_send(recipient, kind, now):
    """The decision ladder is not under test here: every recipient is sent to."""
    return Decision(user_id=recipient.user_id, send=True, reason="ok")


# ── the derivation ───────────────────────────────────────────────────────────


def test_the_tag_is_a_fixed_digest_of_the_account_id():
    assert RECIPIENT_TAG_KEY == "recipient_tag"
    assert push_recipient_tag(_ID) == _TAG
    assert push_recipient_tag(_OTHER) == _OTHER_TAG
    # Normalized as the app normalizes the profile id: trimmed, lowercased.
    assert push_recipient_tag(_ID.upper()) == _TAG
    assert push_recipient_tag(f" {_ID}\n") == _TAG


def test_the_tag_names_one_account_and_never_carries_its_id():
    assert re.fullmatch(r"[0-9a-f]{32}", _TAG)
    assert _ID not in _TAG and _ID.replace("-", "") not in _TAG
    tags = {push_recipient_tag(str(uuid.UUID(int=i))) for i in range(2000)}
    assert len(tags) == 2000, "two accounts would share one tag"


# ── every kind, both doors ──────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("key", sorted(NOTIFICATION_KINDS))
async def test_every_kind_names_its_recipient_when_it_lands(key, monkeypatch):
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    push = _FakePush()
    svc = _svc(push)
    svc.decide = _always_send
    _wire(svc, recipients=[_recipient(user_id=_ID), _recipient(user_id=_OTHER)])

    sent = await svc.notify_users(
        [_ID, _OTHER], kind=key, title="T", body="B", dedup_key="k",
        route={"report_date": "2026-10-29"}, now=NOON_ET,
    )

    assert sent == 2
    data = {call["user_id"]: call["data"] for call in push.calls}
    assert data[_ID][RECIPIENT_TAG_KEY] == _TAG
    assert data[_OTHER][RECIPIENT_TAG_KEY] == _OTHER_TAG, "one account's tag on another's push"
    # Beside, never instead of, what the app already reads.
    assert data[_ID]["kind"] == key and data[_ID]["dedup_key"] == "k"
    assert data[_ID]["report_date"] == "2026-10-29"


@pytest.mark.asyncio
async def test_a_route_can_never_carry_another_accounts_tag(monkeypatch):
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    push = _FakePush()
    svc = _svc(push)
    svc.decide = _always_send
    _wire(svc, recipients=[_recipient(user_id=_ID)])

    await svc.notify_users(
        [_ID], kind=KIND_TICKER_MOVE, title="T", body="B", dedup_key="k",
        route={RECIPIENT_TAG_KEY: _OTHER_TAG}, now=NOON_ET,
    )

    assert push.calls[0]["data"][RECIPIENT_TAG_KEY] == _TAG


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key", sorted(set(NOTIFICATION_KINDS) - {KIND_EARNINGS_RESULT, KIND_EARNINGS_LIVE})
)
async def test_every_kind_names_its_recipient_when_a_held_push_is_flushed(key, monkeypatch):
    """The flush reads the route back from the ledger row, so a tag stored there (or forged into
    it) must lose to the one `_deliver` adds. The two night-hold kinds ask the wake's extra
    questions (`copy_at_wake`), covered by the next test."""
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    kind = get_kind(key)
    push = _FakePush()
    svc = _svc(push)
    svc._claim_due = lambda limit: [{
        "user_id": _ID, "dedup_key": "k", "kind": key, "title": "T", "body": "B",
        "route": {"report_date": "2026-10-29", RECIPIENT_TAG_KEY: _OTHER_TAG}, "attempts": 1,
        "claimed_at": datetime.now(timezone.utc).isoformat(),
    }]
    svc._devices_bulk = lambda ids: {_ID: [{"token": "t", "environment": "sandbox"}]}
    svc.unread_counts_bulk = lambda ids: {_ID: 0}
    svc._preferences_bulk = lambda ids: {_ID: {
        kind.preference_key: True,
        qh.PREF_QUIET_ENABLED: True,
        qh.PREF_QUIET_START: "00:01",
        qh.PREF_QUIET_END: "23:59",
        qh.PREF_TIMEZONE: "America/New_York",
    }}
    svc._category_counts_bulk = lambda ids, category, cutoffs: {uid: 0 for uid in ids}
    svc.mark_state = lambda *a, **k: None
    svc._hold_again = _never
    svc._rewrite_text = _never
    monkeypatch.setattr(earnings_live_sender, "copy_at_wake", _never)

    stats = await svc.flush_deferred()

    assert (stats["sent"], stats["requeued"], stats["failed"]) == (1, 0, 0)
    assert push.calls[0]["data"][RECIPIENT_TAG_KEY] == _TAG


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [KIND_EARNINGS_RESULT, KIND_EARNINGS_LIVE])
async def test_a_night_hold_kind_names_its_recipient_through_the_flush_too(key, monkeypatch):
    """No door around `_deliver`: the night-hold kinds reach it like every other."""
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    push = _FakePush()
    svc = _svc(push)
    svc.mark_state = lambda *a, **k: None
    await svc._deliver(
        _recipient(user_id=_ID), get_kind(key), title="T", body="B", dedup_key="k",
        route={RECIPIENT_TAG_KEY: _OTHER_TAG}, flushing=True,
    )
    assert push.calls[0]["data"][RECIPIENT_TAG_KEY] == _TAG


@pytest.mark.asyncio
async def test_the_tag_reaches_apns_at_the_top_level_and_the_id_never_does(monkeypatch):
    """The app reads `userInfo["recipient_tag"]`: a top-level key beside `kind`, never inside
    `aps`, through the real `PushService.send_to_user`."""
    import app.services.push_service as ps
    from app.services.push_service import PushService

    for name, value in (
        ("APNS_KEY_ID", "KEY123"), ("APNS_TEAM_ID", "TEAM123"),
        ("APNS_AUTH_KEY", "-----PEM-----"), ("APNS_BUNDLE_ID", "com.phan.caydex"),
    ):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    bodies: list = []

    class _Resp:
        status_code = 200
        text = ""

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            bodies.append(json)
            return _Resp()

    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: _Client())
    real = PushService()
    monkeypatch.setattr(real, "_provider_jwt", lambda: "jwt")
    svc = _svc(real)
    svc.mark_state = lambda *a, **k: None

    delivered = await svc._deliver(
        _recipient(user_id=_ID), get_kind(KIND_TICKER_MOVE), title="T", body="B",
        dedup_key="k", route={"report_date": "2026-10-29"},
    )

    assert delivered is True
    body = bodies[0]
    assert body[RECIPIENT_TAG_KEY] == _TAG
    assert RECIPIENT_TAG_KEY not in body["aps"]
    assert body["kind"] == KIND_TICKER_MOVE
    assert _ID not in json.dumps(body), "the raw account id travelled through Apple"


# ── one door ─────────────────────────────────────────────────────────────────


def _calls_named(tree: ast.AST, name: str) -> list:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called == name:
                out.append(node)
    return out


def _method(tree: ast.AST, cls: str, name: str) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name:
                    return item
    raise AssertionError(f"{cls}.{name} is gone — re-derive this guard")


def test_deliver_is_the_only_alert_send_and_it_always_names_the_recipient():
    """AST, so a comment can neither satisfy nor break it."""
    senders, taggers = [], []
    for path in sorted(_APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(_APP).as_posix()
        senders += [rel for _ in _calls_named(tree, "send_to_user")]
        taggers += [rel for _ in _calls_named(tree, "push_recipient_tag")]
    assert senders == ["services/push_dispatch_service.py"], (
        f"an alert send outside `_deliver` carries no recipient tag: {senders}")
    assert taggers == ["services/push_dispatch_service.py"], (
        f"the tag is computed somewhere it could be logged or stored: {taggers}")

    source = (_APP / "services" / "push_dispatch_service.py").read_text(encoding="utf-8")
    deliver = _method(ast.parse(source), "PushDispatchService", "_deliver")
    (send,) = _calls_named(deliver, "send_to_user")
    (tagger,) = _calls_named(deliver, "push_recipient_tag")
    data = next(kw.value for kw in send.keywords if kw.arg == "data")
    assert isinstance(data, ast.Dict)
    assert data.keys[0] is None and ast.unparse(data.values[0]) == "route", "the route goes FIRST"
    assert ast.unparse(data.keys[-1]) == "RECIPIENT_TAG_KEY", "the tag goes LAST"
    assert data.values[-1] is tagger and ast.unparse(tagger) == "push_recipient_tag(uid)"
    others = [ast.unparse(k) for k in data.keys[:-1] if k is not None]
    assert "RECIPIENT_TAG_KEY" not in others and repr(RECIPIENT_TAG_KEY) not in others
    # `uid` is the RECIPIENT's id, bound once, before anything can rebind it.
    binds = [n for n in ast.walk(deliver) if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "uid" for t in n.targets)]
    assert [ast.unparse(b.value) for b in binds] == ["recipient.user_id"]


# ── never logged ─────────────────────────────────────────────────────────────


class _ScriptedPush:
    enabled = True

    def __init__(self, outcome: PushOutcome):
        self._outcome = outcome
        self.calls: list = []

    async def send_to_user(self, user_id, **kw):
        self.calls.append({"user_id": user_id, **kw})
        return self._outcome


def _record_text(record: logging.LogRecord) -> str:
    return "\n".join((
        record.getMessage(), repr(record.args), repr(vars(record)),
        logging.Formatter().format(record),
    ))


async def _every_deliver_outcome(monkeypatch) -> list:
    """`_deliver` through each way it ends; returns the payloads it handed over."""
    sent: list = []
    outcomes = [
        PushOutcome(attempted=1, accepted=1),
        PushOutcome(attempted=2, accepted=1, failures=("sandbox …a1b2c3: 410 Unregistered",)),
        PushOutcome(attempted=1, accepted=0, failures=("sandbox …a1b2c3: 400 BadDeviceToken",)),
    ]
    for outcome in outcomes:
        push = _ScriptedPush(outcome)
        svc = _svc(push)
        svc.mark_state = lambda *a, **k: None
        await svc._deliver(_recipient(user_id=_ID), get_kind(KIND_TICKER_MOVE), title="T",
                           body="B", dedup_key="k", route={})
        sent += [c["data"] for c in push.calls]
    # A retryable flush failure raises, unstamped.
    push = _ScriptedPush(PushOutcome(attempted=1, accepted=0, failures=("x",), retryable=True))
    svc = _svc(push)
    with pytest.raises(PushNotDelivered):
        await svc._deliver(_recipient(user_id=_ID), get_kind(KIND_TICKER_MOVE), title="T",
                           body="B", dedup_key="k", route={}, flushing=True)
    sent += [c["data"] for c in push.calls]
    # No device; devices unread (parked for the next flush); dry run.
    for recipient in (_recipient(user_id=_ID, devices=[]),
                      _recipient(user_id=_ID, devices=[], devices_known=False)):
        svc = _svc(_ScriptedPush(PushOutcome(attempted=0, accepted=0)))
        svc.mark_state = lambda *a, **k: None
        svc._hold_again = lambda *a, **k: True
        await svc._deliver(recipient, get_kind(KIND_TICKER_MOVE), title="T", body="B",
                           dedup_key="k", route={})
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", True)
    svc = _svc(_ScriptedPush(PushOutcome(attempted=0, accepted=0)))
    svc.mark_state = lambda *a, **k: None
    await svc._deliver(_recipient(user_id=_ID), get_kind(KIND_TICKER_MOVE), title="T", body="B",
                       dedup_key="k", route={})
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    return sent


async def _every_apns_answer(monkeypatch) -> list:
    """The real `PushService.send_to_user` through each APNs answer; returns the bodies posted."""
    import app.services.push_service as ps
    from app.services.push_service import PushService

    for name, value in (
        ("APNS_KEY_ID", "KEY123"), ("APNS_TEAM_ID", "TEAM123"),
        ("APNS_AUTH_KEY", "-----PEM-----"), ("APNS_BUNDLE_ID", "com.phan.caydex"),
    ):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(ps, "_retry_delay", lambda resp=None: 0)
    posted: list = []

    class _Resp:
        def __init__(self, status: int, reason: str):
            self.status_code = status
            self.text = json.dumps({"reason": reason})

        def json(self):
            return json.loads(self.text)

    def _client(answer):
        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, headers=None, json=None):
                posted.append(json)
                if isinstance(answer, Exception):
                    raise answer
                return _Resp(*answer)
        return _Client

    data = {"kind": KIND_TICKER_MOVE, "dedup_key": "k", RECIPIENT_TAG_KEY: _TAG}
    devices = [{"token": "tok0123456789", "environment": "sandbox"}]
    answers = [(200, ""), (410, "Unregistered"), (403, "BadEnvironmentKeyInToken"),
               (400, "BadDeviceToken"), (500, "InternalServerError"),
               httpx.ConnectError("refused"), httpx.ReadTimeout("slow")]
    for answer in answers:
        monkeypatch.setattr(ps.httpx, "AsyncClient", lambda _a=answer, **kw: _client(_a)())
        real = PushService()
        monkeypatch.setattr(real, "_provider_jwt", lambda: "jwt")
        monkeypatch.setattr(real, "_prune_token", lambda token: None)
        await real.send_to_user(_ID, title="T", body="B", data=dict(data), devices=devices)

    def _broken(**kw):
        raise RuntimeError("client could not be built")

    monkeypatch.setattr(ps.httpx, "AsyncClient", _broken)
    real = PushService()
    monkeypatch.setattr(real, "_provider_jwt", lambda: "jwt")
    await real.send_to_user(_ID, title="T", body="B", data=dict(data), devices=devices)
    monkeypatch.setattr(settings, "APNS_KEY_ID", "")
    await PushService().send_to_user(_ID, title="T", body="B", data=dict(data), devices=devices)
    return posted


@pytest.mark.asyncio
async def test_the_tag_reaches_no_log_on_any_path(monkeypatch, caplog):
    monkeypatch.setattr(settings, "PUSH_DRY_RUN", False)
    caplog.set_level(logging.DEBUG)

    handed_over = await _every_deliver_outcome(monkeypatch)
    posted = await _every_apns_answer(monkeypatch)

    # Not vacuous: the tag WAS in hand on every send, and these paths DO log.
    assert handed_over and all(d[RECIPIENT_TAG_KEY] == _TAG for d in handed_over)
    assert posted and all(p[RECIPIENT_TAG_KEY] == _TAG for p in posted)
    messages = [r.getMessage() for r in caplog.records]
    for expected in ("push PARTIAL", "parked for the next flush", "DRY RUN",
                     "APNs REFUSED THE PROVIDER KEY", "APNs rejected token", "APNs POST failed",
                     "Push send to user=", "Push disabled"):
        assert any(expected in m for m in messages), f"no {expected!r} record — re-derive"
    leaked = [r.getMessage() for r in caplog.records if _TAG in _record_text(r)]
    assert not leaked, f"the recipient tag reached a log record: {leaked}"
