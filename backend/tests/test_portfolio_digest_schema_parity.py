"""Weekly AI portfolio digest — the backend↔iOS contract (`schemas/portfolio_digest.py`).

Pins the wire shape `Models/PortfolioDigestModels.swift` decodes, so a rename here fails the
build instead of shipping a decode crash: the exact key set of every model, which fields may be
null, the status and trend vocabularies, and that worst-case bodies built by the PRODUCTION
builders validate and serialise. Two sections since 2026-12-12 (owner: "only keep those two"):
`movers` and `snapshots`; the headline is "" (iOS hides an empty one). A section's
`ai_label` (2026-12-12 review) is the server's own label over Cay AI's part of it.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app.schemas import portfolio_digest as sch
from app.services import portfolio_digest_facts as f
from app.services import portfolio_digest_sentences as sent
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
        "key": (str, False), "title": (str, False), "subtitle": (str, True),
        "status": (str, False), "text": (str, False), "rows": (list, False), "note": (str, True), "ai_label": (str, True),
    },
    sch.DigestRowResponse: {
        "label": (str, False), "value": (str, False), "detail": (str, True), "ticker": (str, True),
        "change_pct": (float, True), "trend": (str, True),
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
    assert sch.SECTION_KEYS == ("movers", "snapshots")
    assert sch.SECTION_STATUSES == {"ok", "empty", "unavailable"}
    assert sch.TRENDS == {"up", "down", "same"}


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
                         reasons={}, snapshot=None, snapshot_failed=True)


def _full_facts():
    """Every row form the app decodes: a mover with each reason kind (a written reason, code's
    sector line, a flat week), every snapshot state."""
    held = ["AAA", "BBB", "CCC"]
    ins = SimpleNamespace(holdings_count=3, concentration=None, holdings=[
        SimpleNamespace(ticker=t, status="scored", weight=w, sector="Technology")
        for t, w in zip(held, (50.0, 30.0, 20.0))])

    def quality(levels):
        axes = []
        for key, _ in f.SNAPSHOT_AXES:
            r = levels.get(key, (3, 3))
            rated = [x for x in r if x]
            score = round(sum(rated) / len(rated), 2) if rated else None
            axes.append({"key": key, "score": score,
                         "level": 0 if score is None else int(score + 0.5), "pending": 0,
                         "holdings": [{"ticker": "AAA", "weight_pct": 50.0, "rating": r[0]},
                                      {"ticker": "BBB", "weight_pct": 30.0, "rating": r[1]}]})
        return {"axes": axes, "considered_value_pct": 80.0}

    now = f.read_snapshot(quality({"profitability": (4, 4), "growth": (2, 2), "health": (0, 0)}),
                          held, unread=[("ownership", "AAA")])
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(quality({"price": (0, 0)}), held)),
                          "2026-W49")
    return f.build_facts(
        ins, week=_WEEK, today=date(2026, 12, 12), entered_tickers=held,
        moves=[f.WeeklyMove("AAA", -12.5, f.SOURCE_FMP), f.WeeklyMove("BBB", 3.25, f.SOURCE_FMP),
               f.WeeklyMove("CCC", 0.0, f.SOURCE_FMP)],
        reasons={"AAA": f.MoverReason(card_text="AAA fell after a guidance cut"),
                 "BBB": f.MoverReason(articles=[{"headline": "BBB wins a contract",
                                                 "published_at": "2026-12-09T15:00:00Z"}]),
                 "CCC": f.MoverReason(articles=[])},
        snapshot=now, baseline=then, context={"SPY": -0.4, "XLK": -2.0})


def test_a_full_digest_carries_every_row_form_and_validates():
    facts = _full_facts()
    cat = sent.build_catalogue(facts)
    answer = {"summary": "Technology stocks fell this week, while BBB rose after a contract win.",
              "insight": sent.default_pick(cat), "reasons": {"M2": "Rose after a contract win."}}
    body = svc._assemble(facts, cat, answer, datetime(2026, 12, 12, 15, tzinfo=timezone.utc))
    data = json.loads(sch.PortfolioDigestResponse(
        status=sch.STATUS_READY, portfolio_id=_PID, week=svc.week_response(_WEEK),
        digest=body).model_dump_json())
    sch.PortfolioDigestResponse.model_validate(data)
    movers, snaps = data["digest"]["sections"]
    assert [(r["label"], r["value"], r["detail"], r["trend"]) for r in movers["rows"]] == [
        ("AAA", "-12.5%", "Technology stocks also fell this week.", None),   # code's line
        ("BBB", "+3.3%", "Rose after a contract win.", None),                 # Cay AI's
        ("CCC", "0.0%", None, None),          # a flat week has nothing to explain
    ]
    assert movers["title"] == "Top Movers" and movers["ai_label"] == "Insight"
    assert movers["subtitle"] is None and snaps["subtitle"] is None    # the week before: not said
    assert movers["text"].startswith("Technology stocks fell") and snaps["ai_label"] == "Insight"
    trends = {r["label"]: (r["value"], r["detail"], r["trend"]) for r in snaps["rows"]}
    assert trends["Profitability"] == ("Moderate → Solid", "Up", "up")
    assert trends["Growth"] == ("Moderate → Soft", "Down", "down")
    assert trends["Price"] == ("Moderate", "No earlier rating to compare", None)
    assert trends["Financial Health"] == ("Not rated", "Was Moderate", None)
    assert trends["Insiders & Ownership"] == ("Not known yet", None, None)
    assert {r["trend"] for r in snaps["rows"]} <= sch.TRENDS | {None}
    assert snaps["text"] and data["digest"]["headline"] == ""


def test_a_worst_case_digest_from_the_production_builders_validates():
    facts = _worst_case_facts()
    body = svc._assemble(facts, (), {"summary": "Ignored: no row to sum up.", "insight": [],
                                     "reasons": {}},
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
            assert s["text"] == "" and s["ai_label"] is None


def test_week_dates_are_iso_strings_the_app_can_parse():
    w = svc.week_response(_WEEK)
    assert date.fromisoformat(w.start_date) == date(2026, 12, 7)
    assert date.fromisoformat(w.end_date) == date(2026, 12, 11)
    assert datetime.fromisoformat(w.flips_at).utcoffset() is not None
    assert w.label == "2026-W50"


def test_a_stored_digest_body_round_trips_through_the_cache_shape():
    facts = _full_facts()
    cat = sent.build_catalogue(facts)
    body = svc._assemble(facts, cat, {"summary": "BBB rose after a contract win.",
                                      "insight": sent.default_pick(cat),
                                      "reasons": {"M2": "Rose after a contract win."}},
                         datetime(2026, 12, 12, 15, tzinfo=timezone.utc))
    stored = json.loads(json.dumps(body.model_dump(mode="json")))
    assert svc._body_of({"digest": stored}) == body
    assert svc._body_of({"digest": {"headline": 1}}) is None
    assert svc._body_of({}) is None


def test_the_ai_label_is_code_owned_and_only_this():
    """iOS draws `ai_label` as sent (`PortfolioDigestSectionDTO.shownAILabel`) beside the spark
    icon: owner 2026-12-13, "let's use the spark icon and "Insight" only ... for both"."""
    assert f.AI_LABEL == "Insight"
    labels = {n: v for n, v in vars(f).items() if n.endswith("AI_LABEL")}
    assert labels == {"AI_LABEL": "Insight"}
