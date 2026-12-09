"""The detail screens' pre-market / after-hours answer (`GET /{asset}/{symbol}/extended-hours`).

Decoded by iOS `ExtendedHoursResponseDTO` (`Models/ExtendedHoursModels.swift`); pinned by
`tests/test_extended_hours_detail.py`.

* ``session`` / ``price`` / ``as_of`` — the newest print after the last regular bar, all
  three or none. ``session`` is named by the print's OWN stamp (``as_of``, ET wall clock):
  at 05:00 Monday, before any pre-market trade, it is still Friday's ``after_hours``.
* ``session_date`` — the regular session the tail belongs to (``YYYY-MM-DD``); None when
  there is no tail.
* ``after_hours_bars`` — that session's own after-hours bars at the requested interval,
  oldest first; empty unless there is a print. Never a later day's pre-market.

No move is computed here: the client measures it from the price it shows (four services
feed the four headers), so the line and the big number always agree.
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.chart_history import ChartBar


class ExtendedHoursResponse(BaseModel):
    symbol: str
    session: Optional[Literal["pre_market", "after_hours"]] = None
    price: Optional[float] = None
    as_of: Optional[str] = None
    session_date: Optional[str] = None
    after_hours_bars: List[ChartBar] = Field(default_factory=list)
