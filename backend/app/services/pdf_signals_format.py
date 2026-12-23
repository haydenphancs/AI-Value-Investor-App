"""App-parity formatters for the report PDF's signal sections (owner 2026-12-21).

"Make sure the data on the pdf must match with the report": the PDF's Insider & Management,
Hidden Market Signals and Institutions blocks print what the in-app report prints — the same
numbers, rounding, labels and empty states. Each function below ports ONE named iOS formatter
(named in its docstring) so the two can be read side by side.

Swift's `Double.rounded()` rounds half AWAY from zero; Python's `round` rounds half to even, so
every whole-number rounding here goes through `display_score` (the same half-away port the
headline score uses). `String(format: "%.1f")` and Python's `f"{x:.1f}"` are both C printf,
correctly rounded, so those are used as they are.

Every function is total: None, a wrong type, NaN or one malformed row among good ones gives the
app's degraded output or a "—", never a crash and never a wrong number.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Optional

from app.utils.display_score import display_score

# Light-mode hexes of the app tokens these cells use.
GREEN = "#16A34A"   # AppColors.bullish / confidenceBuybacks / HoldersColors.buyVolume
RED = "#DC2626"     # AppColors.bearish / HoldersColors.sellVolume
GREY = "#6B7280"    # AppColors.textSecondary
CAUTION = "#9A6100"  # AppColors.caution (light) — `AppColors.neutral` is an alias of it
ORANGE = "#D97706"  # AppColors.alertOrange
INK = "#0F172A"     # AppColors.textPrimary

# Swift `.whitespaces`: spaces and tabs (Unicode Zs), never newlines.
_SWIFT_WS = " \t\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a" \
            "\u202f\u205f\u3000"

# A plain decimal, as Swift's `Double(String)` reads one. Python's float() also takes "1_000",
# "inf" and non-ASCII digits; those are refused here (an infinite bound falls back like an
# unparseable one).
_DECIMAL = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\Z", re.ASCII)


def _num(v: Any) -> Optional[float]:
    """A finite float, or None (a bool, a non-number, NaN and ±inf are absent). An int past
    the float range (a JSONB numeric decodes to an unbounded Python int) is absent too, never
    an OverflowError that fails the whole PDF."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _text(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _dicts(v: Any) -> list[dict]:
    return [r for r in v if isinstance(r, dict)] if isinstance(v, list) else []


def _swift_double(s: str) -> Optional[float]:
    if not _DECIMAL.match(s):
        return None
    f = float(s)
    return f if math.isfinite(f) else None


def us_date_label(raw: Any) -> str:
    """`HoldersDateFormatters.displayFormatter` ("MM/dd/yyyy") over a "yyyy-MM-dd" date.

    An unparseable date prints as given: the app falls back to TODAY there (`?? Date()`),
    a date nobody filed. Nothing at all prints "—"."""
    s = _text(raw)
    if not s:
        return "—"
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return s
    return f"{d.month:02d}/{d.day:02d}/{d.year:04d}"


# ── Insider activity ─────────────────────────────────────────────────────────

def flow_row_has_activity(row: Any) -> bool:
    """`SmartMoneyFlowDataPointDTO.toDisplayModel`: `has_activity ?? (buy > 0 || sell > 0)` —
    an explicit flag wins, either way."""
    if not isinstance(row, dict):
        return False
    flag = row.get("has_activity")
    if isinstance(flag, bool):
        return flag
    return (_num(row.get("buy_volume")) or 0.0) > 0 or (_num(row.get("sell_volume")) or 0.0) > 0


_SENTIMENTS = {"positive": ("Positive", GREEN), "negative": ("Negative", RED)}


def insider_sentiment(raw: Any) -> tuple[str, str]:
    """`TickerReportResponse.mapInsiderSentiment` + `InsiderSentiment.color`: anything that is
    not "positive" / "negative" (any case) is Neutral, drawn in `AppColors.neutral` — the
    amber caution token, not the grey secondary text."""
    key = raw.lower() if isinstance(raw, str) else ""
    return _SENTIMENTS.get(key, ("Neutral", CAUTION))


def _count_label(v: Any) -> str:
    n = _num(v)
    if n is None:
        return "—"
    return str(int(n)) if n.is_integer() else f"{n:g}"


def insider_summary_rows(transactions: Any) -> list[dict]:
    """The Buys / Sells table (`ReportInsiderActivityTable.insiderContent`): the stored strings
    verbatim, "Buys" green and anything else red."""
    rows = []
    for t in _dicts(transactions):
        kind = t.get("type")
        kind = kind if isinstance(kind, str) else ""
        rows.append({
            "type": kind,
            "type_color": GREEN if kind == "Buys" else RED,
            "count": _count_label(t.get("count")),
            "shares": t.get("shares") if isinstance(t.get("shares"), str) else "—",
            "value": t.get("value") if isinstance(t.get("value"), str) else "—",
        })
    return rows


def insider_activity_view(insider: Any, recent_rows: list) -> dict:
    """`ReportInsiderActivityTable.hasInsiderActivity` / `flowHasActivity` and the header badge.

    Activity = a Buys/Sells count above zero, a recent trade, or a flow month with activity.
    Without it the app shows one sentence and no table, chart or badge (an all-zero "Buys 0 /
    Sells 0" table read as an error)."""
    insider = insider if isinstance(insider, dict) else {}
    flow_block = insider.get("insider_flow")
    flow = flow_block.get("flow_data") if isinstance(flow_block, dict) else None
    flow_has = any(flow_row_has_activity(f) for f in _dicts(flow))
    counts = any((_num(t.get("count")) or 0.0) > 0 for t in _dicts(insider.get("transactions")))
    label, color = insider_sentiment(insider.get("sentiment"))
    return {
        "has_activity": counts or bool(recent_rows) or flow_has,
        "flow_has_activity": flow_has,
        "sentiment_label": label,
        "sentiment_color": color,
    }


def insider_change_label(change_millions: Any) -> str:
    """`InsiderActivity.formattedChange`: millions of SHARES → "+200 shares", "-1.23M shares",
    "+0.20 shares" (a converted line under one share)."""
    c = _num(change_millions)
    if c is None:
        return "—"
    sign = "+" if c >= 0 else "-"
    exact = abs(c) * 1_000_000
    if 0 < exact < 1:
        return f"{sign}{exact:.2f} shares"
    shares = display_score(exact)       # Swift `.rounded()`: half away from zero
    if shares is None:
        return "—"
    if shares >= 1e9:
        body = f"{shares / 1e9:.2f}B shares"
    elif shares >= 1e6:
        body = f"{shares / 1e6:.2f}M shares"
    elif shares >= 1e3:
        body = f"{shares / 1e3:.0f}K shares"
    else:
        body = f"{shares:.0f} shares"
    return sign + body


_TX_TYPE_COLORS = {
    "Informative Buy": GREEN, "Informative Sell": RED,
    "Uninformative Buy": GREY, "Uninformative Sell": GREY,
}


def insider_type(raw: Any) -> tuple[str, str]:
    """`InsiderActivityDTO.toDisplayModel` (an unknown type reads "Uninformative Sell", as in
    the app) + `InsiderTransactionType.color`."""
    label = raw if isinstance(raw, str) and raw in _TX_TYPE_COLORS else "Uninformative Sell"
    return label, _TX_TYPE_COLORS[label]


def insider_price_label(price: Any, estimated: Any) -> str:
    """`InsiderActivity.formattedPrice` for the Form 4's OWN price: "$150.00", "$0" when there
    is none.

    LICENCE (deliberate divergence from the app, pending owner call #55): a price the filing
    did not show is a market CLOSE standing in for it (`price_estimated`, the app's "~$150.00").
    The PDF is shared outside the signed-in app, and no per-trade market price was on it
    before, so that close prints "—" here — never passed off as the filing's price."""
    if estimated is True:
        return "—"
    p = _num(price)
    if p is not None and p > 0:
        return f"${p:.2f}"
    return "$0"


def recent_insider_rows(activities: Any) -> list[dict]:
    """One row per recent informative trade, in the app's columns: name, role, date · change,
    type, price (`ReportInsiderActivityTable.transactionRow`)."""
    rows = []
    for a in _dicts(activities):
        c = _num(a.get("change_in_millions"))
        type_label, type_color = insider_type(a.get("transaction_type"))
        rows.append({
            "name": _text(a.get("name")),
            "title": _text(a.get("title")),
            "date_label": us_date_label(a.get("date")),
            "change_label": insider_change_label(c),
            "change_color": GREY if c is None else (GREEN if c >= 0 else RED),
            "type_label": type_label,
            "type_color": type_color,
            "price_label": insider_price_label(a.get("price_at_transaction"),
                                               a.get("price_estimated")),
        })
    return rows


# ── Key management ───────────────────────────────────────────────────────────

def ownership_primary_label(manager: dict, chip_pct: Optional[float], pct_label: str) -> str:
    """`KeyManager.ownershipPrimaryText`: "pct% / shares" when the row has no "N% owner" chip
    and a direct-ownership %, else the share count alone. A missing count prints "—"."""
    own = _text(manager.get("ownership")) or "—"
    if pct_label and chip_pct is None:
        return f"{pct_label} / {own}"
    return own


# ── Capital allocation ───────────────────────────────────────────────────────

# The app's `SignalOfConfidenceFormat.mixedCurrencyNote` (2026-12-22), word for word: printed
# under the Capital Allocation strip when the block's quarters mix two reporting currencies
# (`capital_allocation.currency_mixed` True), so its amounts carry no symbol.
MIXED_CURRENCY_NOTE = "Amounts reported in two currencies"


def soc_money(millions: Any, prefix: str = "$") -> str:
    """`SignalOfConfidenceFormat.money(millions:)` (millions of the statements' currency), and
    with ``prefix`` its `money(millions:currency:)` / `inCurrency` (SOC-IOS-1): every "$" is the
    filer's money prefix ("TWD 130B", "-TWD 1.5B", "<TWD 0.1M", "TWD 0"). "$" for US dollars
    and an unknown code (`app.utils.currency.money_prefix`). An empty ``prefix`` is the app's
    `inCurrency(mixed: true)`: amounts in two currencies print no symbol ("130B", "-1.5B",
    "<0.1M", "0")."""
    text = _soc_money_dollars(millions)
    return text.replace("$", prefix) if isinstance(prefix, str) and prefix != "$" else text


def _soc_money_dollars(millions: Any) -> str:
    m0 = _num(millions)
    if m0 is None:
        return "—"
    sign = "-" if m0 < 0 else ""
    m = abs(m0)
    if m == 0:
        return "$0"
    if m < 0.05:
        return sign + "<$0.1M"
    if m < 9.95:
        return sign + f"${m:.1f}M"
    if m >= 1_000_000 or (display_score(m / 1_000) or 0) >= 1_000:
        return sign + f"${m / 1_000_000:.1f}T"
    if m >= 10_000:
        return sign + f"${m / 1_000:.0f}B"
    if m >= 1_000 or (display_score(m) or 0) >= 1_000:
        return sign + f"${m / 1_000:.1f}B"
    return sign + f"${m:.0f}M"


def share_count_change_text(pct: Any) -> str:
    """`SignalOfConfidenceFormat.shareCountChange`: one decimal rounded half away from zero,
    the sign taken from the PRINTED figure ("0.0%", never "+0.0%" or "-0.0%")."""
    p = _num(pct)
    if p is None:
        return "—"
    tenths = display_score(p * 10)
    if tenths is None:
        return "—"
    return "0.0%" if tenths == 0 else f"{tenths / 10:+.1f}%"


def share_count_known(cap: Any) -> bool:
    """`c.shareCountChangeKnown ?? ReportCapitalAllocation.isShareCountChangeMeasured(points:)`.

    The same rule as `pdf_report_service._share_count_change_known` (build_context passes that
    one in, so the PDF has ONE rule): the flag when it is a bool; else a PRESENT points list,
    empty included, is counted (two reported share counts = measured); a block with no
    `data_points` key, `null`, or a non-list keeps its figure, as `isShareCountChangeMeasured(nil)`
    does. The deep door serves the stored JSONB as it is, so a stored pre-flag report without
    the key decodes `dataPoints` as nil and the app prints its figure."""
    if not isinstance(cap, dict) or not cap:
        return True
    flag = cap.get("share_count_change_known")
    if isinstance(flag, bool):
        return flag
    points = cap.get("data_points")
    if not isinstance(points, list):
        return True
    reported = sum(
        1 for p in points
        if isinstance(p, dict) and (_num(p.get("shares_outstanding")) or 0.0) > 0
    )
    return reported >= 2


def shown_share_count_change(pct: Any) -> Optional[float]:
    """iOS `SignalOfConfidenceFormat.roundedShareCountChange`: the change at the PRINTED tenth,
    rounded half away from zero (`(pct * 10).rounded() / 10`, -0 read as 0); None for no
    number. The Diluting / Reducing verdict is graded on this, never on the raw value, so a
    +2.04% change printed "+2.0%" never reads "(Diluting)" past a ±2% bar (SOC-IOS-5)."""
    p = _num(pct)
    if p is None:
        return None
    tenths = display_score(p * 10)
    if tenths is None:
        return None
    return 0.0 if tenths == 0 else tenths / 10


def capital_allocation_cells(cap: Any, share_known: Optional[bool] = None,
                             prefix: str = "$") -> list[dict]:
    """The Capital Allocation strip (`ReportInsiderSection.capitalAllocationCard`): Dividend
    Yield, the newest quarter's buyback spend, and the net share-count change with its verdict
    beyond ±2% (`ReportCapitalAllocation.dividendYieldCellText`, `newestBuyback*`,
    `shareCountVerdict*`). `share_known` is the caller's measured-or-not verdict
    (build_context passes `_share_count_change_known`); None applies `share_count_known`.
    ``prefix``: the block's own money prefix (`capital_allocation.reporting_currency`, "$" when
    unknown), the same one the capital chart's axis prints, so the card never mixes two
    currencies (SOC-IOS-1: "TWD 130B", "TWD 0")."""
    if not isinstance(share_known, bool):
        share_known = share_count_known(cap)
    cap = cap if isinstance(cap, dict) else {}
    yields_known = cap.get("yields_known") is not False
    dy = _num(cap.get("dividend_yield"))
    if not yields_known or dy is None:
        dividend = "—"
    else:
        dividend = f"{dy:.2f}%" if dy > 0 else "None"

    points = _dicts(cap.get("data_points"))
    last = points[-1] if points else None
    period = last.get("period") if last else None
    period = period.strip(_SWIFT_WS) if isinstance(period, str) else ""
    # No quarter at all, or a newest quarter whose cash-flow statement was not filed: "—",
    # never a measured "$0" (iOS `newestBuybackText` returns "—" for both).
    if last is None or last.get("cash_flow_reported") is False:
        buyback, buyback_color = "—", INK
    else:
        amount = _num(last.get("buyback_amount"))
        if amount is None or amount <= 0:
            buyback, buyback_color = soc_money(0, prefix), INK
        else:
            buyback, buyback_color = soc_money(amount, prefix), GREEN

    change = _num(cap.get("share_count_change"))
    shown = shown_share_count_change(change)
    if not share_known:
        share, share_color = "—", GREY
    else:
        share, share_color = share_count_change_text(change), GREY
        if shown is not None and shown > 2.0:
            share, share_color = f"{share} (Diluting)", RED
        elif shown is not None and shown < -2.0:
            share, share_color = f"{share} (Reducing)", GREEN
    return [
        {"label": "Dividend Yield", "value": dividend, "color": INK},
        {"label": f"Buybacks {period}" if period else "Buybacks", "value": buyback,
         "color": buyback_color},
        {"label": "Share Count", "value": share, "color": share_color},
    ]


# ── Short interest ───────────────────────────────────────────────────────────

def short_interest_view(si: Any) -> dict:
    """`ReportHiddenMarketSignalsSection.shortMetrics` + `shortChart`.

    Cells: % of float (red from 10, orange from 5), days to cover, and the 3-month change as a
    WHOLE percent rounded half away from zero, sign and colour from the printed figure (-0.4 is
    a grey "0%"). A missing figure drops its cell, as in the app. Trend: points with a
    "yyyy-MM-dd" settlement date and a share count (0 kept); fewer than two → no chart."""
    si = si if isinstance(si, dict) else {}
    cells = []
    pf = _num(si.get("percent_of_float"))
    if pf is not None:
        cells.append({"label": "% of Float", "value": f"{pf:.1f}%",
                      "color": RED if pf >= 10 else ORANGE if pf >= 5 else INK})
    dtc = _num(si.get("days_to_cover"))
    if dtc is not None:
        cells.append({"label": "Days to Cover", "value": f"{dtc:.1f}", "color": INK})
    change = _num(si.get("change_3m"))
    whole = display_score(change) if change is not None else None
    if whole is not None:
        cells.append({
            "label": "vs 3mo",
            "value": "0%" if whole == 0 else f"{whole:+d}%",
            "color": RED if whole > 0 else GREEN if whole < 0 else GREY,
        })
    trend = []
    for h in _dicts(si.get("history")):
        date = h.get("settlement_date")
        if not isinstance(date, str):
            continue
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            continue
        shares = _num(h.get("shares_short"))
        if shares is None:
            continue
        trend.append((date, shares))
    return {"cells": cells, "trend": trend, "trend_ok": len(trend) >= 2}


# ── Congress ─────────────────────────────────────────────────────────────────

def format_dollar_compact(value: float) -> str:
    """`CongressActivity.formatDollarCompact`: whole units within 0.01 of one ("$15K" for a
    $15,001 bracket edge), one decimal otherwise ("$2.5K")."""
    for scale, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= scale:
            x = value / scale
            whole = display_score(x)
            if whole is not None and abs(x - whole) < 0.01:
                return f"${whole:.0f}{unit}"
            return f"${x:.1f}{unit}"
    return f"${value:.0f}"


def _congress_change_label(change: Optional[float], sign: str) -> str:
    """`CongressActivity.formattedChange`, the fallback for an unreadable range."""
    if change is None:
        return "—"
    a = abs(change)
    if a >= 1000:
        return f"({sign}) ${a / 1000:.2f}B"
    if a >= 1:
        return f"({sign}) ${a:.2f}M"
    return f"({sign}) ${a * 1000:.0f}K"


def congress_range_label(trade: dict) -> tuple[str, str]:
    """`CongressActivity.formattedRange` + `changeColor`: the STOCK Act band, signed by the
    trade's direction — "$1,001 - $15,000" → "(+) $1K - $15K", "Over $50,000,000" →
    "(-) Over $50M"; an unreadable band falls back to the midpoint."""
    change = _num(trade.get("change_in_millions"))
    if change is None:
        # No signed midpoint (the app could not decode the row): the disclosed type decides.
        sign = "-" if trade.get("transaction_type") == "Sale" else "+"
    else:
        sign = "+" if change >= 0 else "-"
    color = GREEN if sign == "+" else RED
    raw = trade.get("amount_range")
    clean = raw.replace("$", "").replace(",", "").strip(_SWIFT_WS) if isinstance(raw, str) else ""
    if " - " in clean:
        parts = clean.split(" - ")
        if len(parts) == 2:
            low = _swift_double(parts[0].strip(_SWIFT_WS))
            high = _swift_double(parts[1].strip(_SWIFT_WS))
            if low is not None and high is not None:
                return (f"({sign}) {format_dollar_compact(low)} - {format_dollar_compact(high)}",
                        color)
    if clean.lower().startswith("over "):
        value = _swift_double(clean[5:].strip(_SWIFT_WS))
        if value is not None:
            return f"({sign}) Over {format_dollar_compact(value)}", color
    return _congress_change_label(change, sign), color


def congress_trade_rows(trades: Any) -> list[dict]:
    """`ReportHiddenMarketSignalsSection.congressRow`: name, role, date · range, owner.

    LICENCE (deliberate divergence from the app, pending owner call #55): the app's row also
    prints `price_at_transaction`, which is a market CLOSE on the trade date (holders_service
    `_find_price_at_date`), not a figure from the disclosure. The PDF is shared outside the
    signed-in app and carried no per-trade price before, so the row leaves it out."""
    rows = []
    for t in _dicts(trades):
        range_label, range_color = congress_range_label(t)
        rows.append({
            "name": _text(t.get("name")),
            "role": _text(t.get("role")),
            "date_label": us_date_label(t.get("date")),
            "range_label": range_label,
            "range_color": range_color,
            "owner": _text(t.get("owner")),
        })
    return rows


# ── Institutions (13F) ───────────────────────────────────────────────────────

def legacy_month_label(month: Any) -> str:
    """`ReportConsensusBar.formatMonthLabel`: "02/2025" → "02/25"; anything else as given."""
    s = month if isinstance(month, str) else ""
    parts = [p for p in s.split("/") if p]          # Swift `split` drops empty pieces
    if len(parts) == 2 and len(parts[1]) == 4:
        return f"{parts[0]}/{parts[1][-2:]}"
    return s


def _format_magnitude(value: float, unit: str) -> str:
    """`SmartMoneyFlowSummary.formatMagnitude` (value in millions)."""
    mag = abs(value)
    if unit == "dollars":
        if mag >= 1000:
            return f"${mag / 1000:.2f}B"
        if mag >= 1:
            return f"${mag:.2f}M"
        if mag >= 0.001:
            return f"${mag * 1000:.0f}K"
        return f"${mag * 1_000_000:.0f}"
    shares = display_score(mag * 1_000_000)
    if shares is None:
        return "—"
    if shares >= 1e9:
        return f"{shares / 1e9:.2f}B shares"
    if shares >= 1e6:
        return f"{shares / 1e6:.2f}M shares"
    if shares >= 1e3:
        return f"{shares / 1e3:.0f}K shares"
    return f"{shares:.0f} shares"


def smart_money_badge(smart_money: dict) -> Optional[dict]:
    """`SmartMoneyNetFlowBadge`: "Net Informative Flow: ±X" from the block's summary
    (`SmartMoneyFlowSummary.formattedNetFlow` / `flowColor`). None when there is no total."""
    summary = smart_money.get("summary")
    if not isinstance(summary, dict):
        return None
    unit = "dollars" if smart_money.get("tab") == "Congress" else "shares"
    usd = _num(summary.get("net_flow_usd_millions"))
    if usd is not None:
        value, unit = usd, "dollars"
    else:
        value = _num(summary.get("total_net_flow"))
        if value is None:
            return None
    direction = 1 if value > 0 else -1 if value < 0 else 0
    sign = "-" if direction < 0 else "+" if direction > 0 else ""
    mark = "~" if summary.get("usd_estimated") is True and unit == "dollars" else ""
    return {
        "label": mark + sign + _format_magnitude(value, unit),
        "color": GREEN if direction > 0 else RED if direction < 0 else GREY,
    }


def _net_item(label: str, net: float) -> dict:
    # Millions of shares → raw shares, so the shared axis reads K/M/B like the insider chart;
    # `net` keeps the signed millions the app's own axis is drawn from (`institution_net_bars`).
    return {"label": label, "up": max(net, 0.0) * 1e6, "down": max(-net, 0.0) * 1e6, "net": net}


def institution_flow(wsc: Any) -> dict:
    """`ReportConsensusBar.hasInstitutionalData` / `hedgeFundFlowContent`, ONE predicate with
    the app: any smart-money quarter with activity → every quarter as ONE net bar
    (`net_flow ?? buy − sell`) plus the net-flow badge; else any legacy month with buying or
    selling → every month as one net bar (buy − sell); else no data ("No recent institutional
    trading activity."). The estimated gross buy/sell split is never drawn: 13F files only the
    net."""
    wsc = wsc if isinstance(wsc, dict) else {}
    smart = wsc.get("hedge_fund_smart_money")
    smart = smart if isinstance(smart, dict) else {}
    quarters = _dicts(smart.get("flow_data"))
    if any(flow_row_has_activity(r) for r in quarters):
        items = []
        for r in quarters:
            net = _num(r.get("net_flow"))
            if net is None:
                net = (_num(r.get("buy_volume")) or 0.0) - (_num(r.get("sell_volume")) or 0.0)
            month = r.get("month")
            items.append(_net_item(month.replace("\n", " ").strip() if isinstance(month, str)
                                   else "", net))
        return {"has_data": True, "items": items, "badge": smart_money_badge(smart)}
    months = _dicts(wsc.get("hedge_fund_flow_data"))
    if any((_num(r.get("buy_volume")) or 0.0) > 0 or (_num(r.get("sell_volume")) or 0.0) > 0
           for r in months):
        items = [
            _net_item(legacy_month_label(r.get("month")),
                      (_num(r.get("buy_volume")) or 0.0) - (_num(r.get("sell_volume")) or 0.0))
            for r in months
        ]
        return {"has_data": True, "items": items, "badge": None}
    return {"has_data": False, "items": [], "badge": None}
