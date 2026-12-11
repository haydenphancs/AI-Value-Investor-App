"""Weekly AI portfolio digest — the backend↔iOS contract (`schemas/portfolio_digest.py`).

The iOS DTOs do not exist yet (the iOS phase adds them). Until then this pins the wire shape
the app will decode, so a rename here fails the build instead of shipping a decode crash:
the exact key set of every model, which fields may be null, the status vocabulary, and that
worst-case bodies built by the PRODUCTION builders validate and serialise.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app.schemas import portfolio_digest as sch
from app.services import portfolio_digest_facts as f
from app.services import portfolio_digest_service as svc
from app.utils.market_hours import ET

_PID = "d4d4d4d4-0000-4000-8000-000000000004"
_WEEK = f.covered_week(datetime(2026, 12, 12, 10, tzinfo=ET))

# The contract. Changing a line here is changing what the shipped app decodes.
_KEYS = {
    sch.PortfolioDigestResponse: {
        "status": (str, False), "portfolio_id": (str, False), "week": (dict, True),
        "digest": (dict, True), "stale_reason": (str, True), "message": (str, True),
        "required_tier": (str, True), "min_consent_version": (int, True),
    },
    sch.DigestWeekResponse: {
        "label": (str, False), "start_date": (str, False), "end_date": (str, False),
        "flips_at": (str, False),
    },
    sch.DigestBodyResponse: {
        "headline": (str, False), "sections": (list, False), "holdings_count": (int, False),
        "generated_at": (str, False), "disclaimer": (str, False),
    },
    sch.DigestSectionResponse: {
        "key": (str, False), "title": (str, False), "status": (str, False), "text": (str, False),
        "rows": (list, False), "note": (str, True),
    },
    sch.DigestRowResponse: {
        "label": (str, False), "value": (str, False), "detail": (str, True), "ticker": (str, True),
        "change_pct": (float, True),
    },
}


@pytest.mark.parametrize("model", list(_KEYS))
def test_the_field_set_and_nullability_are_pinned(model):
    fields = model.model_fields
    assert set(fields) == set(_KEYS[model]), f"{model.__name__} changed shape"
    for name, (_kind, nullable) in _KEYS[model].items():
        required = fields[name].is_required()
        has_none_default = not required and fields[name].default is None
        assert has_none_default == nullable, f"{model.__name__}.{name} nullability changed"


def test_the_status_vocabulary_is_pinned():
    assert sch.DIGEST_STATUSES == {
        "ready", "outdated", "none", "generating", "degraded", "capped", "not_enough_data",
        "locked", "consent_required", "disabled", "unavailable",
    }
    assert sch.STALE_REASONS == {"holdings_changed", "new_week", "format_changed"}
    assert sch.SECTION_KEYS == ("concentration", "movers", "events", "quality")
    assert sch.SECTION_STATUSES == {"ok", "empty", "unavailable"}


def test_every_status_but_ready_and_outdated_has_a_code_owned_message():
    no_digest = sch.DIGEST_STATUSES - {sch.STATUS_READY, sch.STATUS_OUTDATED}
    assert set(svc.STATUS_MESSAGES) == no_digest


@pytest.mark.parametrize("status", sorted(sch.DIGEST_STATUSES - {"ready", "outdated"}))
def test_every_no_digest_body_validates_and_round_trips(status):
    body = svc.status_response(status, _PID, week=_WEEK)
    again = sch.PortfolioDigestResponse.model_validate(json.loads(body.model_dump_json()))
    assert again == body and again.digest is None and again.message


def _worst_case_facts():
    bare = SimpleNamespace(score=None, holdings_count=2, effective_holdings=None, message=None,
                           sector_count=None, concentration=None, total_value=None,
                           holdings=[SimpleNamespace(ticker="AAA", status="scored", weight=None),
                                     SimpleNamespace(ticker="BBB", status="unpriced", weight=None)])
    return f.build_facts(bare, week=_WEEK, today=date(2026, 12, 12), entered_tickers=["AAA", "BBB"],
                         moves=[f.WeeklyMove("AAA", None, reason=f.REASON_READ_FAILED)],
                         events=None, quality=None)


def test_a_worst_case_digest_from_the_production_builders_validates():
    facts = _worst_case_facts()
    body = svc._assemble(facts, {"headline": "AAA and BBB are held."},
                         datetime(2026, 12, 12, 15, tzinfo=timezone.utc))
    resp = sch.PortfolioDigestResponse(status=sch.STATUS_READY, portfolio_id=_PID,
                                       week=svc.week_response(_WEEK), digest=body)
    data = json.loads(resp.model_dump_json())
    sch.PortfolioDigestResponse.model_validate(data)
    assert [s["key"] for s in data["digest"]["sections"]] == list(sch.SECTION_KEYS)
    for s in data["digest"]["sections"]:
        assert s["status"] in sch.SECTION_STATUSES
        assert isinstance(s["text"], str) and isinstance(s["rows"], list)
        if s["status"] != sch.SECTION_OK:
            assert s["text"] == ""


def test_week_dates_are_iso_strings_the_app_can_parse():
    w = svc.week_response(_WEEK)
    assert date.fromisoformat(w.start_date) == date(2026, 12, 7)
    assert date.fromisoformat(w.end_date) == date(2026, 12, 11)
    assert datetime.fromisoformat(w.flips_at).utcoffset() is not None
    assert w.label == "2026-W50"


def test_a_stored_digest_body_round_trips_through_the_cache_shape():
    facts = _worst_case_facts()
    body = svc._assemble(facts, {"headline": "AAA and BBB are held."},
                         datetime(2026, 12, 12, 15, tzinfo=timezone.utc))
    stored = json.loads(json.dumps(body.model_dump(mode="json")))
    assert svc._body_of({"digest": stored}) == body
    assert svc._body_of({"digest": {"headline": 1}}) is None
    assert svc._body_of({}) is None
