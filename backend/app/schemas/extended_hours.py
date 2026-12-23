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
* ``bar_interval`` — the size of every bar in this answer (``"1min"`` … ``"1hour"``), the
  requested interval (2026-12-22). A server before then answered ``interval=1min`` with
  5-minute bars and sent no such field; a client stamps the bars with this, and without it
  treats a 1-minute answer as 5-minute bars. Optional only for that older contract; every
  answer this server builds carries it.

The ``overnight_*`` fields are the night session's (21:00-04:00 ET; 2026-12-18). Every field
above keeps its meaning at night, so an older client still shows its after-hours line:

* ``overnight_enabled`` — the server switch (`OVERNIGHT_SESSION_ENABLED`): whether the
  client may offer the 24-hour chart at all. The rest is empty while it is False.
* ``overnight_price`` / ``overnight_as_of`` — the newest night print, only while it is the
  newest trade since the last regular close. Both or neither.
* ``overnight_date`` / ``overnight_bars`` — the trade date of the newest night and its bars
  at the requested interval, oldest first (from 21:00 the evening before). Only for a
  request with ``overnight=true``; both or neither.

No move is computed here: the client measures it from the price it shows (four services
feed the four headers), so the line and the big number always agree.
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.chart_history import ChartBar


class ExtendedHoursResponse(BaseModel):
    symbol: str
    bar_interval: Optional[Literal["1min", "5min", "15min", "30min", "1hour"]] = None
    session: Optional[Literal["pre_market", "after_hours"]] = None
    price: Optional[float] = None
    as_of: Optional[str] = None
    session_date: Optional[str] = None
    after_hours_bars: List[ChartBar] = Field(default_factory=list)
    overnight_enabled: bool = False
    overnight_price: Optional[float] = None
    overnight_as_of: Optional[str] = None
    overnight_date: Optional[str] = None
    overnight_bars: List[ChartBar] = Field(default_factory=list)
