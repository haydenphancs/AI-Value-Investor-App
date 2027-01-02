"""A market cap in the currency of the statements it is compared with (2026-12-20).

FMP gives an ADR's market cap in the TRADING currency (the profile's ``currency``, US dollars)
and its statements in the REPORTING one (``reportedCurrency``). Dividing one by the other is
off by the exchange rate: TSM's TWD dividends over a dollar cap read as a 22% yield, and BABA's
CNY liabilities under a dollar cap turned a Grey Altman Z into "Distress".

The only currency-consistent cap FMP sends is ``key-metrics-ttm.marketCap``. It may be used
ONLY when the two currencies are known and differ: INFY files in USD and trades in USD, yet its
key-metrics cap is in INR (~95x), so reading it unconditionally breaks a correct ticker.

One rule, shared by the Signal of Confidence, the Health Check and its snapshot fallback, the
Price card's fallback rungs, the Overview fallback and the report collector. Pure; no I/O.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Mapping, Optional, Set

from app.utils.currency import currency_code

logger = logging.getLogger(__name__)

__all__ = [
    "currencies_differ",
    "rough_rate",
    "statement_currency_market_cap",
    "statement_currency_rate",
    "statement_currencies",
    "trading_currency",
]

# Rough units per US dollar (the European Central Bank's of 2026-12-31, where it lists one), to tell
# amounts apart only — never a conversion. The rate derived from FMP's two caps must sit within
# `_RATE_BAND` of it, so a key-metrics cap that is still in dollars (rate ~1 for a TWD filer), in a
# third currency, or has a dropped digit is refused. The band is wide on purpose, so ordinary currency
# moves never trip it. A currency with no entry (ARS, TRY: they move too fast to list) is not checked.
_UNITS_PER_USD: Dict[str, float] = {
    "EUR": 0.94, "GBP": 0.79, "CHF": 0.87, "CAD": 1.44, "AUD": 1.54, "NZD": 1.87, "SGD": 1.3,
    "CNY": 6.67, "HKD": 7.84, "TWD": 31.0, "JPY": 163.0, "KRW": 1330.0, "INR": 93.5,
    "IDR": 18500.0, "PHP": 64.0, "THB": 34.0, "MYR": 4.2, "VND": 25500.0,
    "DKK": 7.1, "SEK": 10.6, "NOK": 10.0, "PLN": 4.2, "ILS": 3.4, "ZAR": 18.0,
    "BRL": 5.7, "MXN": 20.0, "CLP": 940.0, "COP": 4000.0, "PEN": 3.5,
}
_RATE_BAND = 3.0
# For `rough_rate` alone, whose reader asks for no more than the distance between two caps allows
# (`share_classes._us_share_factor`). YPF's are ten times apart: half or twice this rate still tells them
# from each other. Argentina's wholesale rate of 2026-12-30.
_FAST_UNITS_PER_USD: Dict[str, float] = {"ARS": 1630.0}


def _first_dict(raw: Any) -> Dict[str, Any]:
    """``raw`` itself when it is a dict, else a list answer's first row, else {}."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], dict):
        return raw[0]
    return {}


def _positive(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def _profile_cap(profile: Any) -> Optional[float]:
    row = _first_dict(profile)
    return _positive(row.get("mktCap")) or _positive(row.get("marketCap"))


def trading_currency(profile: Any) -> Optional[str]:
    """The currency the profile's price and market cap are in, or None when it does not say."""
    return currency_code(_first_dict(profile).get("currency"))


def statement_currencies(statements: Any) -> Set[str]:
    """The known ``reportedCurrency`` codes of one statement row or a list of rows. A row that
    declares none adds nothing (unknown is never assumed to be USD)."""
    rows: List[Any] = list(statements) if isinstance(statements, (list, tuple)) else [statements]
    codes = (currency_code(r.get("reportedCurrency")) for r in rows if isinstance(r, dict))
    return {c for c in codes if c}


def currencies_differ(profile: Any, statements: Any) -> bool:
    """True when the trading currency is known and some statement row declares another one.
    False when they match or either is unknown — the trading-currency cap then stands."""
    trading = trading_currency(profile)
    return trading is not None and bool(statement_currencies(statements) - {trading})


def _single_statement_currency(
    profile: Any, statements: Any, ticker: Optional[str],
) -> Optional[str]:
    codes = statement_currencies(statements)
    if len(codes) == 1:
        return next(iter(codes))
    logger.warning(
        "[statement-currency-mixed] ticker=%s: statement rows declare %s — no single currency "
        "to put the market cap in", ticker or "?", ", ".join(sorted(codes)),
    )
    return None


def _table_rate(
    trading: Optional[str], statement: str, units: Mapping[str, float] = _UNITS_PER_USD,
) -> Optional[float]:
    per_usd = units.get(statement)
    base = 1.0 if trading == "USD" else units.get(trading or "")
    return per_usd / base if per_usd is not None and base is not None else None


def rough_rate(profile: Any, statements: Any) -> Optional[float]:
    """About how many units of the statements' currency make one of the trading currency: 1.0 when
    both are known and the same, None when one is not known, the rows name several, or the tables
    above have no entry. It tells two amounts apart; it never converts one."""
    trading, codes = trading_currency(profile), statement_currencies(statements)
    if trading is None or len(codes) != 1:
        return None
    if codes == {trading}:
        return 1.0
    return _table_rate(trading, next(iter(codes)), {**_UNITS_PER_USD, **_FAST_UNITS_PER_USD})


def _plausible_rate(rate: float, trading: Optional[str], statement: str) -> bool:
    expected = _table_rate(trading, statement)
    return expected is None or expected / _RATE_BAND <= rate <= expected * _RATE_BAND


def statement_currency_rate(
    profile: Any, statements: Any, key_metrics_ttm: Any, *, ticker: Optional[str] = None,
) -> Optional[float]:
    """Statement-currency units per one unit of the trading currency.

    * 1.0 when the currencies match or EITHER is unknown (today's behaviour);
    * FMP's key-metrics-ttm cap / the profile's cap when they are known and differ;
    * None — logged — when they differ and there is no usable rate: a cap is missing, not a
      positive finite number, the rate is implausible (`_UNITS_PER_USD`), or the statement
      rows disagree on their currency. The caller then shows "unknown", never a number.
    """
    if not currencies_differ(profile, statements):
        return 1.0
    statement = _single_statement_currency(profile, statements, ticker)
    if statement is None:
        return None
    trading = trading_currency(profile)
    local_cap = _positive(_first_dict(key_metrics_ttm).get("marketCap"))
    cap = _profile_cap(profile)
    rate = local_cap / cap if local_cap is not None and cap is not None else None
    if rate is None or not math.isfinite(rate) or rate <= 0:
        logger.warning(
            "[statement-currency-rate-missing] ticker=%s: statements in %s, price in %s, and "
            "no usable market cap pair (key metrics %r, profile %r) — no conversion",
            ticker or "?", statement, trading, local_cap, cap,
        )
        return None
    if not _plausible_rate(rate, trading, statement):
        logger.warning(
            "[statement-currency-rate-implausible] ticker=%s: %.6g %s per %s from the key "
            "metrics cap %r and the profile cap %r — refused, no conversion",
            ticker or "?", rate, statement, trading, local_cap, cap,
        )
        return None
    return rate


def statement_currency_market_cap(
    profile: Any,
    statement_row: Any,
    key_metrics_ttm: Any,
    *,
    trading_cap: Any = None,
    ticker: Optional[str] = None,
) -> Optional[float]:
    """The current market cap in the currency of ``statement_row`` (one row, or every row that
    goes into the ratio).

    * the profile's cap — or ``trading_cap``, when the caller already picked one —
      unchanged when the currencies match or EITHER is unknown (None when there is none);
    * FMP's key-metrics-ttm cap when they are known and differ;
    * None when they differ and that cap is missing or unsafe (`statement_currency_rate`).

    ``key_metrics_ttm`` is the TTM row (or the raw list answer), never an annual or quarterly
    key-metrics row: that cap is as old as its period end.
    """
    cap = _positive(trading_cap) or _profile_cap(profile)
    if not currencies_differ(profile, statement_row):
        return cap
    if _profile_cap(profile) is None:
        # No dollar cap to check the rate against, but the local cap stands on its own.
        if _single_statement_currency(profile, statement_row, ticker) is None:
            return None
        return _positive(_first_dict(key_metrics_ttm).get("marketCap"))
    if statement_currency_rate(profile, statement_row, key_metrics_ttm, ticker=ticker) is None:
        return None
    return _positive(_first_dict(key_metrics_ttm).get("marketCap"))
