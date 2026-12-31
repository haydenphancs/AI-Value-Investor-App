"""One 13F quarter diff, and the words said about it — shared by both whale writers.

`whale_service._diff_quarters` (the live profile) and `hydrate_whales._diff_quarters` (the
nightly sweep) write the same rows. Two copies of the per-ticker rules disagreed on a
zero-share position, told a net SELLER he was "Net accumulating", and named what an investor
OWNS as what he was buying (2026-12-19 review). Both are thin wrappers over `diff_13f_quarters`
now, and both take their behaviour and fallback texts from here.

* `align_13f_symbols` — the same security under two symbols (a rename, or a symbol FMP lost)
  is one position, matched by CUSIP. Without it BK read as "Closed" by all 11 of its holders.
* `diff_13f_quarters` — trades, totals and counts over the FULL diff; only the 50 largest
  trades are kept, so every figure is taken before that cut.
* `traded_behavior` / `rule_based_sentiment` / `trade_phrases` — text from the trades' dollars,
  never from trade counts or from the portfolio's largest sectors.

Pure: no I/O, no model call. Never raises on a malformed extract row.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from app.services._whale_common import (
    SECTOR_COLORS,
    SPLIT_SUPPRESS,
    calc_13f_trade_dollars,
    congress_range_from_insights,
    format_amount_short,
    generate_trade_summary,
    is_13f_non_share_row,
    is_implausible_share_flow,
    names_line,
    positions_word,
    restate_prev_shares_confirmed,
    thirteen_f_book_value,
    thirteen_f_row_symbol,
    thirteen_f_share_positions,
    top_named_sectors,
)
from app.services._whale_congress import trade_kinds
from app.services.thirteen_f_splits import may_hide_a_split

logger = logging.getLogger(__name__)

#: A position change smaller than this is noise, not a trade.
MIN_TRADE_DOLLARS = 1_000.0
#: How many trades a 13F group STORES (owner decision); its counts and totals cover them all.
STORED_TRADES = 50
#: The part of a book that may carry no symbol in a quarter read as "nothing changed".
MAX_UNNAMED_WEIGHT = 0.01
#: Net dollars under this share of everything traded are no direction at all.
BALANCED_NET_SHARE = 0.05


def _finite(value: Any) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


# ── The same security under two symbols ──────────────────────────────


def _symbols_by_cusip(raw: Any) -> Dict[str, Optional[str]]:
    """``{CUSIP: symbol}`` of a filing's share rows. ``None``: the CUSIP is there without a
    symbol. A CUSIP filed under two different symbols is left out (nothing to match on)."""
    from app.services.trillion_club.rules import normalize_cusip

    seen: Dict[str, Set[str]] = {}
    for row in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(row, dict) or is_13f_non_share_row(row):
            continue
        cusip = normalize_cusip(row.get("securityCusip"))
        if cusip:
            symbols = seen.setdefault(cusip, set())
            sym = thirteen_f_row_symbol(row)
            if sym:
                symbols.add(sym)
    return {c: (next(iter(s)) if s else None) for c, s in seen.items() if len(s) <= 1}


def _relabel(raw: Any, symbol_by_cusip: Mapping[str, str]) -> Any:
    from app.services.trillion_club.rules import normalize_cusip

    if not symbol_by_cusip:
        return raw
    out = []
    for row in raw:
        new = (
            symbol_by_cusip.get(normalize_cusip(row.get("securityCusip")) or "")
            if isinstance(row, dict) else None
        )
        out.append({**row, "symbol": new} if new else row)
    return out


def align_13f_symbols(
    current_raw: Any, previous_raw: Any, *, log_ctx: str = "",
) -> Tuple[Any, Any]:
    """Both quarters' extract rows with one symbol per security.

    * no symbol now, one before → the previous symbol (the position stays in the holdings);
    * no symbol before, one now → the current one (it is not a "New" position);
    * two symbols → the current one, but only when the old symbol is gone from the current
      filing, so two share classes (GOOG / GOOGL) can never be merged.

    Matched on the full 9-character CUSIP only; a rename that also changed the CUSIP stays an
    exit plus a new position. Rows are copied, never mutated. Idempotent."""
    if not isinstance(current_raw, (list, tuple)) or not isinstance(previous_raw, (list, tuple)):
        return current_raw, previous_raw
    current, previous = _symbols_by_cusip(current_raw), _symbols_by_cusip(previous_raw)
    held_now = {s for s in current.values() if s}
    to_current: Dict[str, str] = {}
    to_previous: Dict[str, str] = {}
    for cusip in current.keys() & previous.keys():
        now, before = current[cusip], previous[cusip]
        if now == before:
            continue
        if now is None:
            to_current[cusip] = before
        elif before is None or before not in held_now:
            to_previous[cusip] = now
    if to_current or to_previous:
        logger.info(
            "13F symbols (%s): %d position(s) kept the symbol FMP lost (%s); %d previous "
            "position(s) relabelled to the current symbol (%s)",
            log_ctx, len(to_current), ", ".join(sorted(to_current.values())[:10]) or "none",
            len(to_previous),
            ", ".join(sorted(
                f"{previous[c] or '?'}→{s}" for c, s in to_previous.items())[:10]) or "none",
        )
    return _relabel(current_raw, to_current), _relabel(previous_raw, to_previous)


def log_unnamed_13f_value(raw: Any, *, log_ctx: str = "") -> float:
    """Dollars of a filing's share rows that carry no symbol at all (so are in no holding and
    no total). Logged when they are 1% of the book or more — a blue chip FMP lost the symbol
    of for two quarters running would otherwise just vanish."""
    unnamed: Dict[str, float] = {}
    total = 0.0
    for row in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(row, dict) or is_13f_non_share_row(row):
            continue
        value = max(0.0, _finite(row.get("value")))
        total += value
        if value and not thirteen_f_row_symbol(row):
            key = f"{row.get('nameOfIssuer') or '?'} ({row.get('securityCusip') or 'no CUSIP'})"
            unnamed[key] = unnamed.get(key, 0.0) + value
    lost = sum(unnamed.values())
    if total > 0 and lost / total >= 0.01:
        top = sorted(unnamed.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        logger.warning(
            "13F symbols (%s): %.1f%% of the share book has no symbol and is not shown: %s",
            log_ctx, lost / total * 100,
            ", ".join(f"{k} {format_amount_short(v)}" for k, v in top),
        )
    return lost


# ── The diff ─────────────────────────────────────────────────────────


def _moved_like_a_split(
    prev_shares: float, prev_value: float, curr_shares: float, curr_value: float,
) -> bool:
    """Shares and implied price moved inversely, by about the same factor — the signature
    `thirteen_f_splits.suspicious_split_tickers` calls strong."""
    if min(prev_shares, prev_value, curr_shares, curr_value) <= 0:
        return False
    share_ratio = curr_shares / prev_shares
    price_ratio = (prev_value / prev_shares) / (curr_value / curr_shares)
    return (
        not 0.7 < share_ratio < 1.4
        and abs(share_ratio - price_ratio) <= 0.35 * share_ratio
    )


def _present(position: Optional[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """A row of zero shares worth (next to) nothing is an empty line, not a position."""
    if position is None or (
            position["shares"] <= 0 and position["value"] < MIN_TRADE_DOLLARS):
        return None
    return position


def readable_13f_book(raw: Any) -> bool:
    """False when a filing has share rows and not one of them is a position: no symbols, or no
    share counts. That is a bad extract, never an investor who sold everything — diffed, it
    booked the whole other quarter as sold (or bought). A filing of nothing but puts and calls
    is readable, and so holds no shares."""
    rows = list(raw) if isinstance(raw, (list, tuple)) else []
    if all(isinstance(r, dict) and is_13f_non_share_row(r) for r in rows):
        return True
    return any(p["shares"] > 0 for p in thirteen_f_share_positions(rows).values())


def no_trade_is_proven(current_raw: Any, previous_raw: Any) -> bool:
    """Whether a diff that found no trade, and withheld none, means NOTHING changed — the only
    reason to remove a stored group. Not when part of a book carries no symbol (the diff never
    sees it), and not when both books are the same to the dollar: prices move, so that is one
    filing served for both quarters."""
    books = []
    for raw in (current_raw, previous_raw):
        positions = thirteen_f_share_positions(raw)
        if log_unnamed_13f_value(raw) > MAX_UNNAMED_WEIGHT * thirteen_f_book_value(positions):
            return False
        books.append({t: (p["shares"], p["value"]) for t, p in positions.items()})
    return books[0] != books[1] or not books[0]         # puts and calls alone hold no shares


class FiledFlows(NamedTuple):
    """What every ticker of the filing did, not only the stored fifty: the signed dollars, the
    trade type, and whether no share position is left."""
    dollars: Dict[str, float] = {}
    types: Dict[str, str] = {}
    emptied: bool = False


def diff_13f_quarters(
    current_raw: Any,
    previous_raw: Any,
    filing_date: str,
    total_current_value: float,
    split_ratios: Optional[Mapping[str, float]] = None,
    unclassified_tickers: Optional[Iterable[str]] = None,
    *,
    log_ctx: str = "",
    withheld: Optional[List[str]] = None,
    lookup_failed: Optional[Iterable[str]] = None,
    unreadable: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """One quarter's trade group, or ``None`` when no trade can be stated.

    ``withheld`` (out-parameter) receives every ticker whose change could not be checked, so a
    ``None`` with entries in it is "not known", never "nothing changed". ``unreadable``
    (out-parameter) receives those of them FMP served without a share count or a value: they
    may have traded, so a stored card that holds a trade of one is left whole
    (`whale_service.stored_13f_card_names`).

    A 13F reports positions, not transactions, and the reported VALUE moves with the share
    price. So a trade is the change in SHARES at the implied price (`calc_13f_trade_dollars`),
    after the previous count is put on the current split basis (``split_ratios``: the ratios
    confirmed between the two quarter ends). A position on one side only is its own value.

    ``unclassified_tickers`` — an unnameable corporate action, a lookup that failed, or a
    suspect over the lookup cap: the row is WITHHELD when its change is implausibly large or
    looks like a split, because a wrong share basis turns a seller into a buyer.
    ``lookup_failed`` — those of them whose lookup failed: withheld on any move a split could
    hide (`may_hide_a_split`), since the next run asks again.

    Skipped: a change, or a position without a share count, under `MIN_TRADE_DOLLARS`.

    Besides the stored columns the group carries ``buy_count`` / ``sell_count`` /
    ``new_count`` / ``closed_count`` / ``new_total`` and ``adds`` (every increase, for the Home
    "funds adding" card), all taken before the cut to `STORED_TRADES` — and ``flows``
    (`FiledFlows`), which the writer removes (`take_flows`) before persisting.
    """
    if not current_raw:
        return None
    ratios = split_ratios or {}
    unclassified = set(unclassified_tickers or ())
    failed = set(lookup_failed or ())
    current_raw, previous_raw = align_13f_symbols(current_raw, previous_raw, log_ctx=log_ctx)
    gaps: Dict[str, Set[str]] = {}
    current_map = thirteen_f_share_positions(current_raw, gaps=gaps)
    prev_map = thirteen_f_share_positions(previous_raw, gaps=gaps)
    withheld = withheld if withheld is not None else []
    unreadable = unreadable if unreadable is not None else []
    if not (readable_13f_book(current_raw) and readable_13f_book(previous_raw)):
        withheld.extend(sorted(current_map.keys() | prev_map.keys()))   # writers stop earlier
        return None
    prev_total = thirteen_f_book_value(prev_map)

    trades: List[Dict[str, Any]] = []
    for ticker in current_map.keys() | prev_map.keys():
        curr, prev = _present(current_map.get(ticker)), _present(prev_map.get(ticker))
        sides = [p for p in (curr, prev) if p is not None]
        missing = gaps.get(ticker, set())
        if missing or any(p["shares"] <= 0 for p in sides):
            # Half a position (one manager's line without its count, a value FMP lost) reads
            # as a sale, a purchase or nothing at all. It is none of them: it is not known.
            # The same count is no trade only where a split could be seen: the lookup asks about
            # positions with a value on both sides, and it answered.
            unchanged = (
                "shares" not in missing and len(sides) == 2
                and curr["shares"] == prev["shares"]
                and ratios.get(ticker, 1.0) == 1.0 and ticker not in failed
                and (curr["value"] > 0) == (prev["value"] > 0))
            if not unchanged:
                unreadable.append(ticker)
            continue
        if not sides:
            continue
        curr_shares, curr_value = (curr["shares"], curr["value"]) if curr else (0, 0.0)
        prev_shares, prev_value = (prev["shares"], prev["value"]) if prev else (0, 0.0)

        if curr and prev:
            raw_prev_shares = prev_shares
            prev_shares = restate_prev_shares_confirmed(
                prev_shares, curr_shares, ratios.get(ticker, 1.0),
                prev_value=prev_value, curr_value=curr_value,
            )
            if prev_shares is SPLIT_SUPPRESS:
                logger.warning(
                    "13F diff (%s): %s — split %s:1 and trading cannot be told apart; no trade "
                    "written", log_ctx, ticker, ratios.get(ticker),
                )
                withheld.append(ticker)
                continue
            # Gated on `unclassified`, not on size alone: ungated, the 50% rule drops about
            # one real 13F change in ten (Citadel +212% in XOM).
            if ticker in unclassified and (
                is_implausible_share_flow(curr_shares - prev_shares, curr_shares)
                or (prev_shares == raw_prev_shares
                    and _moved_like_a_split(prev_shares, prev_value, curr_shares, curr_value))
                or (ticker in failed and min(prev_value, curr_value) > 0 and may_hide_a_split(
                    curr_shares / raw_prev_shares,
                    (prev_value / raw_prev_shares) / (curr_value / curr_shares)))
            ):
                logger.warning(
                    "13F diff (%s): %s went %.0f → %.0f shares beside a corporate action that "
                    "could not be checked — no trade written",
                    log_ctx, ticker, raw_prev_shares, curr_shares,
                )
                withheld.append(ticker)
                continue
            action, amount = calc_13f_trade_dollars(
                curr_shares=curr_shares, curr_value=curr_value,
                prev_shares=prev_shares, prev_value=prev_value,
                min_amount=MIN_TRADE_DOLLARS,
            )
            if action is None:
                continue
            trade_type = "Increased" if action == "BOUGHT" else "Decreased"
        else:
            action, trade_type, amount = (
                ("BOUGHT", "New", float(curr_value)) if curr
                else ("SOLD", "Closed", float(prev_value))
            )
            if amount < MIN_TRADE_DOLLARS:
                continue

        prev_alloc = prev_value / prev_total * 100 if prev_total > 0 and prev_value > 0 else 0
        new_alloc = (
            curr_value / total_current_value * 100
            if total_current_value > 0 and curr_value > 0 else 0
        )
        trades.append({
            "ticker": ticker,
            "company_name": (curr or prev)["name"],
            "action": action,
            "trade_type": trade_type,
            "amount": amount,
            "previous_allocation": round(prev_alloc, 2),
            "new_allocation": round(new_alloc, 2),
            "date": filing_date,
        })
    if unreadable:
        unreadable.sort()
        withheld.extend(unreadable)
        logger.warning(
            "13F diff (%s): %d position(s) without a share count or a value (%s) — no trade "
            "written for them", log_ctx, len(unreadable), ", ".join(unreadable[:10]),
        )
    if not trades:
        return None

    trades.sort(key=lambda t: (-t["amount"], t["ticker"]))
    buys = [t for t in trades if t["action"] == "BOUGHT"]
    sells = [t for t in trades if t["action"] == "SOLD"]
    new = [t for t in trades if t["trade_type"] == "New"]
    closed = [t for t in trades if t["trade_type"] == "Closed"]
    bought, sold = sum(t["amount"] for t in buys), sum(t["amount"] for t in sells)
    net = bought - sold
    net_action = "BOUGHT" if net >= 0 else "SOLD"

    # Gross figures, unsigned: "Net accumulating with +$155.2M in buying" stood under a net
    # SOLD $2.23B.
    insights: List[str] = []
    if buys:
        insights.append(
            f"Bought {format_amount_short(bought)} across {len(buys)} {positions_word(len(buys))}")
    if sells:
        insights.append(
            f"Sold {format_amount_short(sold)} across {len(sells)} {positions_word(len(sells))}")
    if new:
        insights.append(names_line("New positions", (t["ticker"] for t in new)))
    if closed:
        insights.append(names_line("Exited", (t["ticker"] for t in closed)))

    return {
        "date": filing_date,
        "trade_count": len(trades),
        "net_action": net_action,
        "net_amount": abs(net),
        "summary": generate_trade_summary(
            buys, sells, net_action, n_buys=len(buys), n_sells=len(sells),
            # Over the LARGER of the two books: a fund that sold most of its book nets 250% of
            # what is left, and one that bought a new book nets thousands of percent of the old.
            net_pct=abs(net) / max(prev_total, total_current_value) * 100
            if max(prev_total, total_current_value) > 0 else None),
        "insights": insights,
        "trades": trades[:STORED_TRADES],
        "buy_count": len(buys),
        "sell_count": len(sells),
        "new_count": len(new),
        "closed_count": len(closed),
        "new_total": sum(t["amount"] for t in new),
        "adds": [
            {"ticker": t["ticker"], "amount": round(t["amount"]), "type": t["trade_type"]}
            for t in buys
        ],
        "flows": FiledFlows(
            dollars={
                t["ticker"]: t["amount"] if t["action"] == "BOUGHT" else -t["amount"]
                for t in trades
            },
            types={t["ticker"]: t["trade_type"] for t in trades},
            emptied=not any(p["shares"] > 0 for p in current_map.values()),
        ),
    }


def take_flows(trade_group: Optional[Dict[str, Any]]) -> FiledFlows:
    """Remove and return the group's ``flows`` — thousands of entries on a big book, needed for
    the behaviour sentence and nowhere after it."""
    return (trade_group.pop("flows", None) or FiledFlows()) if trade_group else FiledFlows()


# ── Company names ────────────────────────────────────────────────────


def better_name(current: Any, ticker: str, profile_name: Any) -> str:
    """``profile_name`` when ``current`` is only the ticker or the filing's upper-case issuer
    name ("APPLE INC"), else ``current``."""
    name = str(current or "").strip() or ticker
    if isinstance(profile_name, str) and profile_name.strip() and (
        name == ticker or name.isupper()
    ):
        return profile_name.strip()
    return name


def apply_company_names(rows: Any, names: Mapping[str, Any]) -> None:
    """Upgrade ``company_name`` in place on holdings or 13F trades. Trades are built before
    the names are known; a name is no part of a stored trade's key, so nothing is re-created."""
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and row.get("ticker"):
            row["company_name"] = better_name(
                row.get("company_name"), row["ticker"], names.get(row["ticker"]))


# ── What the investor DID ────────────────────────────────────────────


def _trades(trade_group: Optional[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    trades = (trade_group or {}).get("trades")
    return [t for t in trades if isinstance(t, Mapping)] if isinstance(trades, list) else []


def side_counts(trade_group: Optional[Mapping[str, Any]]) -> Tuple[int, int]:
    """``(buys, sells)`` of the whole filing; counted from the trades when the group predates
    the counts."""
    group = trade_group or {}
    if group.get("buy_count") is not None and group.get("sell_count") is not None:
        return int(group["buy_count"]), int(group["sell_count"])
    trades = _trades(group)
    return (
        sum(t.get("action") == "BOUGHT" for t in trades),
        sum(t.get("action") == "SOLD" for t in trades),
    )


def _focus(
    sign: int, flows: Mapping[str, float], sector_by_ticker: Mapping[str, Optional[str]],
    types: Mapping[str, str],
) -> Tuple[Optional[str], str]:
    """What moved most in one direction (``sign`` +1 bought, -1 sold), or None — and
    ``"New"`` / ``"Closed"`` when what is named was opened or fully sold, so the verb can say so.

    A sector is named only when it is certain: its NET is in that direction, larger than
    everything traded whose sector is unknown (a closed position has no sector on file, and
    could turn the sign), and no single fund or unknown ticker moved more. Otherwise the two
    largest tickers are named — one, when only one of them was opened or closed ("Reducing EA"
    stood beside "Exited: EA")."""
    side = sorted(
        ((t, abs(v)) for t, v in flows.items() if v * sign > 0), key=lambda kv: (-kv[1], kv[0]))
    if not side:
        return None, ""
    nets: Dict[str, float] = {}
    unknown, largest_loose = 0.0, 0.0
    for ticker, value in flows.items():
        sector = sector_by_ticker.get(ticker)
        if sector in SECTOR_COLORS:
            nets[sector] = nets.get(sector, 0.0) + value
            continue
        if not sector:
            unknown += abs(value)
        if value * sign > 0:
            largest_loose = max(largest_loose, abs(value))
    if nets:
        name, net = max(nets.items(), key=lambda kv: (kv[1] * sign, kv[0]))
        if net * sign > max(unknown, largest_loose):
            return f"{name.lower()} stocks", ""
    whole = "New" if sign > 0 else "Closed"
    named = [t for t, _ in side[:2]]
    kinds = [types.get(t) == whole for t in named]
    if len(set(kinds)) > 1:
        named, kinds = named[:1], kinds[:1]
    return " and ".join(named), whole if kinds[0] else ""


def traded_behavior(
    trade_group: Optional[Mapping[str, Any]],
    sector_by_ticker: Optional[Mapping[str, Optional[str]]] = None,
    *,
    flows: Optional[FiledFlows] = None,
) -> Dict[str, str]:
    """``behavior_summary``: "was <action> <primaryFocus> and <secondaryAction>
    <secondaryFocus>" — the direction from net DOLLARS, the focus from what was TRADED.

    It was the trade COUNT and the portfolio's largest sectors, so Cruz, who sold only GS, was
    "Reducing bitcoin holdings", and a fund that was a net buyer with many small sells read
    "Reducing". ``flows``: the whole filing (`take_flows`); without it (a politician), the
    disclosed trades, whose figures order the tickers and are never printed."""
    if not trade_group:
        return {
            "action": "Holding", "primaryFocus": "existing positions",
            "secondaryAction": "Maintaining", "secondaryFocus": "portfolio allocation",
        }
    # Only a 13F says what is still held: a politician's New / Closed are inferred.
    dollars, types, emptied = flows or FiledFlows()
    if not dollars:
        dollars = {}
        for t in _trades(trade_group):
            ticker = str(t.get("ticker") or "").strip()
            if ticker and t.get("action") in ("BOUGHT", "SOLD"):
                sign = 1 if t["action"] == "BOUGHT" else -1
                dollars[ticker] = dollars.get(ticker, 0.0) + sign * _finite(t.get("amount"))
    sectors = sector_by_ticker or {}
    (bought, opened), (sold, closed) = (
        _focus(1, dollars, sectors, types), _focus(-1, dollars, sectors, types))
    if emptied:
        return {
            "action": "Exiting", "primaryFocus": sold or "every disclosed position",
            "secondaryAction": "Holding", "secondaryFocus": "no share positions",
        }
    trim = "Exiting" if closed else "Trimming"
    gross = sum(abs(v) for v in dollars.values())
    net = _finite(trade_group.get("net_amount"))

    if not bought and not sold:
        action = "Accumulating" if trade_group.get("net_action") == "BOUGHT" else "Reducing"
        return {
            "action": action if net > 0 else "Rebalancing",
            "primaryFocus": "disclosed positions",
            "secondaryAction": "Adjusting", "secondaryFocus": "position sizes",
        }
    if bought and sold and net < BALANCED_NET_SHARE * gross:
        return {
            "action": "Rebalancing", "primaryFocus": f"toward {bought}",
            "secondaryAction": trim, "secondaryFocus": sold,
        }
    if trade_group.get("net_action") == "BOUGHT":
        return {
            "action": "Accumulating", "primaryFocus": bought or "disclosed positions",
            "secondaryAction": trim if sold else "Holding",
            "secondaryFocus": sold or "other positions",
        }
    return {
        "action": "Exiting" if closed else "Reducing",
        "primaryFocus": sold or "disclosed positions",
        "secondaryAction": ("Opening" if opened else "Adding to") if bought else "Holding",
        "secondaryFocus": bought or "other positions",
    }


_TYPE_WORDS = {
    "New": "new position", "Increased": "added",
    "Closed": "fully closed", "Decreased": "reduced, still held",
}


def trade_phrases(
    trade_group: Optional[Mapping[str, Any]], action: str, n: int = 3, *, typed: bool = True,
) -> List[str]:
    """The ``n`` largest trades in one direction: "META (new position)", "GOOGL (reduced, still
    held)". ``typed=False`` for a politician — a disclosure says what was traded, never what is
    still held, so it gives the ticker, with its kind when it is not plain stock ("NVDA
    (Options)": a put bought is no purchase of NVDA)."""
    out: List[str] = []
    for t in _trades(trade_group):
        ticker = str(t.get("ticker") or "").strip()
        if t.get("action") != action or not ticker:
            continue
        words = (
            _TYPE_WORDS.get(str(t.get("trade_type") or "")) if typed
            else trade_kinds(t.get("company_name"))
        )
        phrase = f"{ticker} ({words})" if words else ticker
        if phrase not in out:
            out.append(phrase)
        if len(out) >= n:
            break
    return out


def disclosed_side(
    trade_group: Mapping[str, Any], action: str, word: str, *, both: bool, n: int = 5,
) -> str:
    """One side of a politician's filing: "purchases ($50K – $100K) in MSFT, NVDA (Options)".

    Each side keeps its own range and its own tickers. One direction over all of them said
    Gottheimer was "net buying ($50K – $100K) in MSFT, CBZ, UTZ" when CBZ and UTZ were sales."""
    rng = congress_range_from_insights(trade_group.get("insights"), action)
    if not rng and not both:
        rng = trade_group.get("net_amount_range")
    text = f"{word} ({rng})" if rng else word
    named = trade_phrases(trade_group, action, n + 1, typed=False)
    if len(named) > n:
        return f"{text}, the largest in {', '.join(named[:n])}"
    return f"{text} in {', '.join(named)}" if named else text


def rule_based_sentiment(
    holdings: Sequence[Mapping[str, Any]],
    trade_group: Optional[Mapping[str, Any]],
    sectors: Any,
    is_congress: bool = False,
    *,
    unconfirmed: bool = False,
) -> str:
    """The summary paragraph without a model: the live profile's text, and the nightly sweep's
    fallback.

    A politician's is about the latest disclosure alone: their holdings are reconstructed from
    years of disclosures, and naming them as recent activity described one WBD sale as trading
    in ten stocks. Dollar RANGES only.

    ``unconfirmed``: no trade group, and not because nothing changed — every change had to be
    withheld (a split nobody could check, a position FMP did not serve whole), or the two
    books could not be told apart (`no_trade_is_proven`)."""
    if is_congress:
        if not trade_group:
            return "No recent trades have been disclosed."
        buys, sells = side_counts(trade_group)
        if buys and sells:
            shown = "; ".join((
                disclosed_side(trade_group, "BOUGHT", "purchases", both=True),
                disclosed_side(trade_group, "SOLD", "sales", both=True),
            ))
        else:
            bought = trade_group.get("net_action") == "BOUGHT"
            shown = disclosed_side(
                trade_group, "BOUGHT" if bought else "SOLD", "buying" if bought else "selling",
                both=False)
        return (
            f"The latest disclosure shows {shown}. Amounts are STOCK Act ranges disclosed on a 30–45 day lag. "
            f"Activity summary: {trade_group.get('summary') or 'disclosed trades'}."
        )

    named = top_named_sectors(sectors, 1)
    top_tickers = ", ".join(str(h["ticker"]) for h in list(holdings)[:5] if h.get("ticker"))
    book = f"Portfolio concentrated in {named[0] if named else 'various sectors'}"
    book += f" with top positions in {top_tickers}." if top_tickers else "."
    if not top_tickers:
        book = "The latest filing reports no share positions."
    if not trade_group and unconfirmed:
        return f"{book} Changes since the previous quarter could not be confirmed."
    if not trade_group:
        return (
            f"{book} Recent activity shows stable positioning with no significant changes."
        )
    word = "buying" if trade_group.get("net_action") == "BOUGHT" else "selling"
    return (
        f"{book} Recent filing shows net {word} of "
        f"{format_amount_short(_finite(trade_group.get('net_amount')))}. "
        f"Activity summary: {trade_group.get('summary') or 'active rebalancing'}."
    )


__all__ = [
    "MIN_TRADE_DOLLARS", "STORED_TRADES", "align_13f_symbols", "apply_company_names",
    "better_name", "diff_13f_quarters", "disclosed_side", "log_unnamed_13f_value",
    "no_trade_is_proven",
    "readable_13f_book", "rule_based_sentiment", "side_counts", "take_flows", "trade_phrases", "traded_behavior",
]
