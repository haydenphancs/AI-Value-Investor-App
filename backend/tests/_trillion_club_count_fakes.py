"""The reads behind the club's share-count check, for tests that are about something else.

Every company of these fakes has ``SHARES`` shares, in FMP's closes and in the app's current cap
alike, so the check never has anything to say. ``test_trillion_club_share_counts.py`` is the file
that is about the check.
"""

from __future__ import annotations

SHARES = 10_000_000_000


class AgreeingShareCounts:
    """For an FMP fake that keeps ``history`` (symbol -> dated market-cap rows, newest first, or
    something that raises). Stands in for the price service too: pass the same object as ``quotes=``."""

    def _priced(self, symbol):
        rows = self.history.get(symbol)
        return [{"symbol": r.get("symbol"), "date": r.get("date"), "close": r["marketCap"] / SHARES}
                for r in rows if isinstance(r, dict) and type(r.get("marketCap")) in (int, float)
                and 0 < r["marketCap"] < float("inf")] if isinstance(rows, list) else []

    def _newest(self, symbol):
        return next(iter(self._priced(symbol)), {"date": None, "close": 100.0})

    async def get_historical_prices(self, symbol, from_date=None, to_date=None):
        self.calls["prices"].append(symbol)
        return [r for r in self._priced(symbol) if from_date <= str(r["date"]) <= to_date]

    async def get_quotes_checked(self, symbols):
        return {s: {"symbol": s, "price": self._newest(s)["close"],
                    "marketCap": self._newest(s)["close"] * SHARES} for s in symbols}, frozenset()

    async def get_close_snapshots(self, symbols):
        return {s: {"close": self._newest(s)["close"], "trade_date": self._newest(s)["date"]} for s in symbols}
