"""
Schema-parity test for the Tracking Assets feed (GET /api/v1/tracking/assets).

Pins `TrackingFeedResponse` and every nested response (TrackedAssetResponse,
AlertResponse, WhaleTradeItemResponse, AnalystRatingItemResponse,
InsiderTransactionItemResponse) against the iOS Swift Codable decoders in
frontend/ios/ios/Models/TrackingModels.swift. A renamed/dropped/re-typed key
crashes the Assets tab (Holdings list or an alert card) on decode in prod, so
this fails before the app does.

The key sets below mirror the iOS `CodingKeys`. Update BOTH sides together.
No network / Supabase — models are built inline at their worst case.

Run: cd backend && ./venv/bin/pytest tests/test_tracking_feed_schema_parity.py -x
"""

from __future__ import annotations

from app.schemas.tracking import (
    AlertResponse,
    AnalystRatingItemResponse,
    InsiderTransactionItemResponse,
    TrackedAssetResponse,
    TrackingFeedResponse,
    WhaleTradeItemResponse,
)

# ── Mirror the iOS CodingKeys (snake_case wire keys) ────────────────────

ASSET_KEYS = {
    "ticker", "company_name", "price", "change_percent", "previous_close",
    "sparkline_data",
    # The sparkline's time axis — where the series sits inside this asset's own
    # session, as fractions of the row's width. Without them iOS spread N points
    # edge-to-edge, so a 10:15 row was pixel-identical to a completed day.
    "spark_from", "spark_to",
    # The day the sparkline draws (2026-12-24): Optional, null when unknown; iOS decodes it
    # leniently as `String?` and keeps a shown line only while it is still that day's.
    "spark_day",
    "logo_url", "sector", "country", "market_cap",
    "shares", "market_value", "asset_type",
    # Companion bools for the two non-Optional floats above (the `pe_known` pattern):
    # iOS decodes them as `Bool?` and renders "—" when False. Added 2026-09-11.
    "price_known", "change_known",
    # The pre-market / after-hours print (2026-10-30): all three Optional, all three
    # null in the regular session and on rows with no extended session. iOS decodes
    # them leniently as `Double?` / `String?` and draws the chip only when all are set.
    "extended_price", "extended_change_percent", "extended_session",
    # The sparkline's gray after-hours tail (2026-11-11): a list (empty, never null) and
    # two Optional fractions, all set or all empty. iOS decodes them leniently
    # (`[Double]?` filtered finite, `Double?`) and draws the tail only when all three are
    # usable, outside the regular session.
    "extended_sparkline", "extended_regular_share", "extended_span_to",
    # The night session's print and its move (2026-12-18), both or neither; Optional, lenient.
    "overnight_price", "overnight_change_percent",
    # The star date (2026-10-31): `watchlist_items.added_at` as UTC
    # "YYYY-MM-DDTHH:MM:SS.mmmZ", the Holdings "Date Added" sort key. Optional; iOS
    # decodes it leniently as `String?` (TrackedAssetDTO `addedAt`).
    "added_at",
    # The "Delisted" label (2026-11-13, `app/schemas/listing_status.py`): four Optional keys,
    # all null unless `listing_status_service` confirms a delisting; iOS decodes `String?`.
    "listing_status", "delisted_date", "delisted_exchange", "last_trade_date",
}
ALERT_KEYS = {
    "type", "title", "description", "ticker", "company_name", "day", "month",
    "report_time", "eps_estimate", "revenue_estimate", "action",
    "total_amount", "time_window_label", "whale_trade_items",
    "analyst_rating_items", "insider_transaction_items",
    # Live earnings results (earnings_live_service), all optional.
    "earnings_status", "report_date", "eps_actual", "revenue_actual",
    "eps_surprise_pct", "revenue_surprise_pct", "eps_basis", "results_preliminary",
    "results_checked_at", "eps_checking", "revenue_checking",
    # The LIVE label (2026-11-20, "LIVE all day until midnight"), optional too.
    "earnings_live_label",
}
WHALE_ITEM_KEYS = {
    "ticker", "company_name", "whale_count", "amount", "raw_amount",
    "raw_amount_low", "raw_amount_high", "is_congress", "lead_whale_id",
    "lead_whale_name", "lead_whale_avatar_name", "lead_whale_firm",
}
ANALYST_ITEM_KEYS = {
    "ticker", "firm_name", "rating_action", "new_rating", "previous_rating",
    "price_target", "previous_price_target", "day", "month",
}
INSIDER_ITEM_KEYS = {
    "ticker", "insider_name", "insider_title", "amount", "raw_amount",
    "day", "month",
}

# iOS non-optional `let` fields — these MUST be present AND non-null or the
# Swift decoder throws keyNotFound / valueNotFound and blanks the whole list.
ASSET_REQUIRED = {
    "ticker", "company_name", "price", "change_percent", "sparkline_data",
    "spark_from", "spark_to",
}
ALERT_REQUIRED = {"type", "title", "description"}
WHALE_ITEM_REQUIRED = {"ticker", "company_name", "whale_count", "amount"}
ANALYST_ITEM_REQUIRED = {"ticker", "firm_name", "rating_action", "new_rating"}
INSIDER_ITEM_REQUIRED = {"ticker", "insider_name", "insider_title", "amount"}


def _worst_case_feed() -> TrackingFeedResponse:
    """Degraded row + one alert of every type, at their most-empty legal shape."""
    asset = TrackedAssetResponse(ticker="", company_name="", price=0.0, change_percent=0.0)
    alerts = [
        AlertResponse(
            type="earnings", title="Earnings Alert", description="",
            ticker="AAPL", company_name="Apple", day=None, month=None,
            report_time=None, eps_estimate=None, revenue_estimate=None,
        ),
        AlertResponse(type="market", title="Market", description=""),
        AlertResponse(
            type="whale_trade", title="Whales Bought", description="",
            action="bought", total_amount="$1K", time_window_label="this week",
            whale_trade_items=[
                WhaleTradeItemResponse(
                    ticker="AAPL", company_name="Apple", whale_count=1,
                    amount="$1K", raw_amount=1000.0,
                )
            ],
        ),
        AlertResponse(
            type="analyst_rating", title="Analyst Ratings", description="",
            time_window_label="this week",
            analyst_rating_items=[
                AnalystRatingItemResponse(
                    ticker="CRM", firm_name="Goldman", rating_action="upgrade",
                    new_rating="Buy",
                )
            ],
        ),
        AlertResponse(
            type="insider_transaction", title="Insider Bought", description="",
            action="bought", total_amount="$1M", time_window_label="this week",
            insider_transaction_items=[
                InsiderTransactionItemResponse(
                    ticker="NVDA", insider_name="CFO", insider_title="CFO",
                    amount="$1M", raw_amount=1_000_000.0,
                )
            ],
        ),
    ]
    # A previous-day card at its most-empty legal shape: the live fields all null.
    recent = [
        AlertResponse(
            type="earnings", title="Earnings Alert", description="",
            ticker="INTC", company_name="Intel", day=29, month="OCT",
            earnings_status="awaiting", report_date="2026-10-29",
        ),
    ]
    return TrackingFeedResponse(assets=[asset], alerts=alerts, recent_earnings_alerts=recent)


def _assert_keys(obj: dict, expected: set, where: str):
    assert set(obj.keys()) == expected, (
        f"{where}: key drift vs iOS CodingKeys.\n"
        f"  missing (iOS expects, backend dropped): {expected - set(obj.keys())}\n"
        f"  extra   (backend added, iOS ignores):   {set(obj.keys()) - expected}"
    )


def _assert_required(obj: dict, required: set, where: str):
    for k in required:
        assert obj.get(k) is not None, f"{where}: required iOS field '{k}' is null/missing"


def test_tracking_feed_schema_parity():
    payload = _worst_case_feed().model_dump()

    assert set(payload.keys()) == {
        "assets", "alerts", "recent_earnings_alerts", "overnight_enabled", "complete",
        "upcoming_known",
    }
    # `complete` (2026-12-21, the feed's time budget) is a plain bool, True by default: a
    # shipped build ignores the key, a newer one re-asks early only on an explicit False.
    assert payload["complete"] is True
    # `upcoming_known` (2026-12-30): the app says "Nothing scheduled" only on true.
    assert payload["upcoming_known"] is True

    # Assets
    assert payload["assets"], "expected at least one asset"
    for asset in payload["assets"]:
        _assert_keys(asset, ASSET_KEYS, "TrackedAssetResponse")
        _assert_required(asset, ASSET_REQUIRED, "TrackedAssetResponse")
        assert isinstance(asset["price"], float)
        assert isinstance(asset["change_percent"], float)
        assert isinstance(asset["sparkline_data"], list)
        # The span is a fraction pair iOS multiplies by the row width. A value
        # outside [0, 1], or an inverted pair, would draw the line off the card
        # or backwards.
        assert isinstance(asset["spark_from"], float)
        assert isinstance(asset["spark_to"], float)
        assert 0.0 <= asset["spark_from"] < asset["spark_to"] <= 1.0

    # Alerts — every alert carries the full AlertResponse key set (the `type`
    # discriminator selects which optionals iOS reads).
    seen_types = set()
    for alert in payload["alerts"]:
        _assert_keys(alert, ALERT_KEYS, "AlertResponse")
        _assert_required(alert, ALERT_REQUIRED, "AlertResponse")
        seen_types.add(alert["type"])

        for item in alert.get("whale_trade_items") or []:
            _assert_keys(item, WHALE_ITEM_KEYS, "WhaleTradeItemResponse")
            _assert_required(item, WHALE_ITEM_REQUIRED, "WhaleTradeItemResponse")
            assert isinstance(item["whale_count"], int)
        for item in alert.get("analyst_rating_items") or []:
            _assert_keys(item, ANALYST_ITEM_KEYS, "AnalystRatingItemResponse")
            _assert_required(item, ANALYST_ITEM_REQUIRED, "AnalystRatingItemResponse")
        for item in alert.get("insider_transaction_items") or []:
            _assert_keys(item, INSIDER_ITEM_KEYS, "InsiderTransactionItemResponse")
            _assert_required(item, INSIDER_ITEM_REQUIRED, "InsiderTransactionItemResponse")

    assert seen_types == {
        "earnings", "market", "whale_trade", "analyst_rating", "insider_transaction",
    }

    # The previous trading day's cards ride in their own list, in the same row shape, and
    # only ever as earnings rows (the iOS merge reads them as `.earnings`).
    assert payload["recent_earnings_alerts"], "expected at least one recent earnings card"
    for alert in payload["recent_earnings_alerts"]:
        _assert_keys(alert, ALERT_KEYS, "AlertResponse (recent_earnings_alerts)")
        _assert_required(alert, ALERT_REQUIRED, "AlertResponse (recent_earnings_alerts)")
        assert alert["type"] == "earnings"

    # Round-trip: the dumped dict must re-validate (pins required vs optional).
    TrackingFeedResponse.model_validate(payload)


def test_optional_item_lists_serialize_as_null_not_missing():
    """A non-rollup alert leaves the *_items lists as null — iOS decodes them
    as optional arrays, so the keys must still be present."""
    alert = AlertResponse(type="market", title="Market", description="x").model_dump()
    for k in ("whale_trade_items", "analyst_rating_items", "insider_transaction_items"):
        assert k in alert
        assert alert[k] is None


# ── Wire serialization (the mechanism that actually 500s) ───────────────
# This file pinned model SHAPE but never that the model can be RENDERED. FastAPI
# hands the response to Starlette's JSONResponse, which calls
# json.dumps(..., allow_nan=False) — so a NaN that Pydantic happily accepts on a
# required float raises ValueError at render time and 500s the WHOLE feed. That
# gap is exactly how the bare-float() merge loop shipped.

import json
import math


def test_feed_with_extreme_but_finite_values_serializes():
    feed = TrackingFeedResponse(
        assets=[
            TrackedAssetResponse(
                ticker="TINY", company_name="Sub-cent Co",
                price=0.00000123, change_percent=-0.0, previous_close=0.00000121,
                sparkline_data=[0.00000121, 0.00000123],
                market_cap=1.7e14, shares=1e12, market_value=9.9e13,
            ),
            TrackedAssetResponse(
                ticker="HUGE", company_name="Mega Co",
                price=1e12, change_percent=999.99, previous_close=1e11,
                sparkline_data=[1e11, 1e12],
            ),
            TrackedAssetResponse(
                ticker="AAPL", company_name="Apple",
                price=348.91, change_percent=1.48, previous_close=343.82,
                extended_price=349.2, extended_change_percent=0.08,
                extended_session="after_hours",
            ),
        ]
    )
    json.dumps(feed.model_dump(), allow_nan=False)


def test_the_extended_print_is_absent_by_default():
    """A row with no print (the regular session, a coin, an index) sends all three
    keys as null — never a 0.0 placeholder the client could draw as a flat move."""
    dumped = TrackedAssetResponse(ticker="ORCL", company_name="Oracle").model_dump()
    for key in ("extended_price", "extended_change_percent", "extended_session"):
        assert key in dumped and dumped[key] is None, key


def test_the_after_hours_tail_is_empty_by_default():
    """No tail: an EMPTY list (a JSON `null` list would fail a strict Swift decode) and
    two nulls — never 0.0 fractions the client could draw as a zero-width axis."""
    dumped = TrackedAssetResponse(ticker="ORCL", company_name="Oracle").model_dump()
    assert dumped["extended_sparkline"] == []
    assert dumped["extended_regular_share"] is None
    assert dumped["extended_span_to"] is None


def test_required_asset_fields_are_never_null_on_the_wire():
    """`price`, `change_percent` and `sparkline_data` are non-Optional `let`s on
    the Swift side, and Swift arrays decode strictly — one null blanks the whole
    Holdings list, not just the offending row."""
    dumped = TrackedAssetResponse(ticker="ORCL", company_name="Oracle").model_dump()
    for key in ASSET_REQUIRED:
        assert key in dumped, f"{key} missing from the payload"
        assert dumped[key] is not None, f"{key} is null — iOS decode would throw"
    # And the defaults are usable numbers, not sentinels iOS would render as data.
    assert math.isfinite(dumped["price"])
    assert math.isfinite(dumped["change_percent"])
    assert dumped["sparkline_data"] == []
    # A degraded row falls back to FULL width — the exact pre-span behaviour.
    # Defaulting to anything narrower would shrink every row the feed could not
    # place, which is worse than the bug this pair fixes.
    assert (dumped["spark_from"], dumped["spark_to"]) == (0.0, 1.0)


def test_signed_zero_change_percent_would_break_the_ios_sign_logic():
    """Documents WHY the service normalizes with `+ 0.0`. Swift reads
    `-0.0 >= 0` as true (green up-arrow) but formats it "-0.00" — rendering the
    literal string "+-0.00%". Nothing in the schema prevents it, so the guard
    lives in the service and this pins the hazard."""
    leaked = TrackedAssetResponse(
        ticker="X", company_name="X", change_percent=-0.0
    ).model_dump()
    assert math.copysign(1.0, leaked["change_percent"]) == -1.0
    # …which is precisely the value the service must never produce; see
    # test_tracking_service_math.test_barely_negative_change_never_serializes_as_signed_zero.
