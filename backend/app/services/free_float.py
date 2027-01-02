"""A company's free float: one reading and one rule for every screen (2026-12-28).

Home said 97.3% of a stock's free shares were sold short while the stock's own page said 85.60%.
Both divided the same FINRA count by FMP's float, but each kept its own copy of that float: Home
for a day in memory, the page inside its day-long bundle, so the two were from different days.
Another page said 77.44%, on a float row that knew less than half of the company's shares.

* `newest_float_row` remembers FMP's newest shares-float row per ticker and answers every reader
  with it, whoever read it first. Newest by the row's OWN date, never by the time it was read: a
  bundle built yesterday can be opened a minute after Home read today's row.
* `short_percent_of_float` is the one percentage. It is refused (None, never a wrong number) above
  100%, on a float larger than the company itself or a hundredth of it, and, when it is very high,
  on a float row that counts far fewer shares than the company's market value does.
* `ownership_scale` keeps the ownership percentages on the company's own count (2026-12-31).
* Where FMP counts a foreign company's float in other shares than the company, every reader gets the
  row in one unit, or without a float (`_in_one_unit`, 2027-01-01). Where both of the row's counts are
  too low by what one US share stands for, every reader gets both right (`counts_in_full`, 2027-01-01).
* Where FMP's row of the US share overlooks a large owner, the percentage is the home listing's
  (`_as_at_home`, 2027-01-01). Every reader asks FMP through `read_float_row`, which knows them.
* Where FMP counts a foreign company's US shares wrong, every reader gets the float on the count that
  takes the place of FMP's (2027-01-01).

No other I/O, and that one with the caller's client. Process memory only: after a restart the first
reader fills it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Dict, Mapping, NamedTuple, Optional, Tuple

from app.integrations.fmp import FMPClient
from app.services.company_shares_service import get_company_shares_service
from app.utils.depositary_shares import RATIO_CHANGES
from app.utils.share_classes import row_count, shares_beside_cap

__all__ = [
    "FLOAT_ABOVE_COMPANY",
    "FLOAT_TOO_SMALL",
    "OLD_SHARE_COUNT",
    "company_count",
    "counts_far_fewer",
    "counts_in_full",
    "filed_count",
    "filed_percentages",
    "float_problem",
    "float_row_problem",
    "newest_float_row",
    "ownership_count",
    "ownership_scale",
    "read_float_row",
    "remembered_float_row",
    "same_count",
    "short_percent_of_float",
]

logger = logging.getLogger(__name__)

#: Why a float row is not used. Its float is larger than its own share count...
FLOAT_ABOVE_COMPANY = "float_above_company"
#: ...or that count is far below the company's, so the row is from before new shares were issued...
OLD_SHARE_COUNT = "old_share_count"
#: ...or almost nothing of the company would be free. FMP says 1.23M of Berkshire's 1.40B shares,
#: less than one day's trading: the page read "insiders 99.9%" (2026-12-30).
FLOAT_TOO_SMALL = "float_too_small"

#: Genuine short interest essentially never passes the whole float: above it one side is old.
_PERCENT_MAX = 100.0
#: FMP's own two figures drift a few percent apart between refreshes (3% seen).
_FLOAT_OVER_COMPANY = 1.1
#: The least of its own share count a float can be. The wrong rows seen are at 0.09% (BRK-B) and
#: 0.9% (AKTS); the smallest real floats of listed companies are about 2%.
_FLOAT_LEAST_SHARE = 0.01
#: The row's share count against the company's. A company whose second class is not listed can
#: sit far below it and still be right, so the row is doubted only beside a very high percentage:
#: of 162 stored bundles both held for two, and both were wrong.
_COUNT_KNOWN = 2.0 / 3.0
_HIGH_PERCENT = 40.0
#: How far the share count behind a source's ownership percentages may lie from the company's. It
#: is a quarter's average, so a few percent is normal: of 84 stored 13F totals (2026-12-31) 73 lie
#: within this or above it, and in each of the other 11 FMP counts far fewer shares than there are.
_OWNERSHIP_COUNT_KNOWN = 0.9
#: Where FMP's count of the US shares is wrong but its FLOAT does count them: the float stays there, not
#: the percentage. By the annual reports of 2026: RERE's float is its class A shares, to 0.3%; at HERE and
#: PONY FMP counts class A alone, and its percentage says nothing of the founders' class; the three
#: largest holders of MSC leave 17.0M US shares, FMP's float is 13.8M, its percentage would be 60.2M.
_FLOAT_COUNTS_US_SHARES = frozenset({"HERE", "MSC", "PONY", "RERE"})

#: US shares whose free float FMP counts in other shares than the company. One US share stands for
#: several ordinary shares or for a part of one; the float is in the one and the total in the other, or
#: converted twice. Mizuho read "Insiders 80%": 2,437.6M free ORDINARY shares of 12,189.8M US shares.
#: BP read 83%, and CCU, two thirds of which one family's company holds, 35% (2027-01-01).
#: (the real percentage is FMP's times this, about what it is): the second by FMP's own row of the home
#: listing, for DDI by its large holders. It says which of the two the row holds, so a row that FMP has
#: put right by now is left alone.
#: Found with every row FMP has (`shares-float-all`, 19 requests). Never add one for how its number looks:
#: DRDGOLD's float really is half of it, and so is that of many companies without any such ratio.
_FLOAT_UNITS: Dict[str, Tuple[float, float]] = {
    "BBAR": (1 / 3, 34.0),
    "BP": (6.0, 98.0),
    "CCU": (1 / 2, 33.0),
    "DDI": (20.0, 26.0),
    "FANUY": (2.0, 93.0),
    "KEP": (1 / 2, 48.0),
    "MFG": (5.0, 94.0),
    "MNSO": (1 / 4, 28.0),
    "SIM": (1 / 3, 16.0),
    "SKM": (9 / 5, 69.0),
    "TME": (1 / 2, 35.0),
    "ZH": (3.0, 58.0),
}
#: Neither of the two this near, in points: nobody knows, so no float. Zhihu's is 33.3% or 99.9%, and
#: 58% in Hong Kong.
_FLOAT_NEAR = 15.0
#: US shares whose row has the right percentage and two counts that are too low: FMP divided the free shares
#: and the total by what one US share stands for once more than it should, at TAL twice more. TAL read "Free
#: Float 51.1M" of its 608.5M US shares, and nine times the short interest there is (2027-01-01).
#: (too low by this, the US shares there are: by the annual report of 2026 the ordinary shares ÷ those one US
#: share stands for, the free ones in percent on that day). FMP's count behind the market value agrees with
#: each, to a tenth. Which of the two a total is, that count tells: it follows a split and new shares, and the
#: report does not. Whether the free shares have the fault of the total, the percentage of that day tells.
#: Never add one without the company's own paper: FMP's two counts alone do not tell. At Lufax the row was the
#: right one, and the market value ten times too high. And a class that is not listed is missing rightly.
_ROW_COUNTS_TOO_LOW: Dict[str, Tuple[float, float, float]] = {
    "AMBR": (5.0, 471_376_257 / 5, 19.0),
    "GMTL": (5.0, 194_807_981 / 5, 41.8),
    "NBP": (2.3, 265_377_891 / 2.3, 83.8),
    "NTZ": (5.0, 55_073_045 / 5, 42.4),
    "TAL": (9.0, 184_478_272 * 3, 75.6),
}
#: A total more than this many times off, as it stands and put right, is one nobody knows: neither count is
#: shown. Far enough from 2.3, the least of the numbers above, that no total can be taken for both. The free
#: shares are held against the percentage of that day the same way.
_TOTAL_NEAR = 1.3

#: A US share that trades over the counter: five letters, the last one Y, as only three listed companies
#: have them. Nothing FMP sends tells its ratio, and most are a part of one ordinary share. Where at
#: most half of the company is free, only 138 of 365 agree with the row of the ordinary share itself
#: (2027-01-01).
_OTC_US_SHARE = re.compile(r"(?!CRESY|FORTY|RYAAY)[A-Z]{4}Y")
_OTC_DOUBTED = 50.5

#: US shares FMP counts as almost all free, though a parent, a state or a founder holds much of the
#: company: NetEase read "Insiders 0.0%", and its founder has 45% (2027-01-01). FMP's row of the home
#: listing knows the large owners, so the percentage is taken from there.
#: (the home listing, about what is free). Each is here because its large owners, looked up one by one,
#: leave that much, to 8 points. Never add one without them: FMP's row at home can be the wrong one.
#: None where it is: then there is no figure.
#: Left out: Honda, because shares that Japan's banks and companies hold in each other are not free
#: either; Bradesco, Cemig's common share and Cresud, where the US row is the better one.
_HOME_LISTING: Dict[str, Tuple[Optional[str], float]] = {
    "ABEV": ("ABEV3.SA", 26.0),        # AB InBev and the Zerrenner foundation 72%
    "AEG": ("AGN.AS", 81.0),           # its association 18%
    "ASR": ("ASURB.MX", 53.0),         # Chico Pardo and Grupo ADO 45%
    "ATHM": ("2518.HK", 55.0),         # Haier and Ping An 49%
    "BEKE": ("2423.HK", 63.0),         # the founders and Tencent 41%
    "BMA": ("BMA.BA", 64.0),           # Carballo and the Brito family 37%
    "BSAC": ("BSANTANDER.SN", 33.0),   # Santander 67%
    "BUD": ("ABI.BR", 53.0),           # the founding families, Altria and Bevco 52%
    "CDLR": ("CADLR.OL", 64.0),        # BW Altor and Scorpio 41%
    "CHT": ("2412.TW", 61.0),          # the state 43%
    "E": ("ENI.MI", 59.0),             # the state 33%, and 7% bought back
    "ENIC": ("ENELCHILE.SN", 35.0),    # Enel 65%
    "EVO": ("EVT.DE", 83.0),           # Triton and Mubadala 17%
    "FMS": ("FME.DE", 75.0),           # Fresenius 20%, and 5% bought back
    "FORTY": ("FORTY.TA", 62.0),       # Asseco and Bernstein 38%
    "HCM": ("0013.HK", 61.0),          # CK Hutchison 38%
    "HDL": ("9658.HK", 30.0),          # the founders 60%, and the trusts of the share plan
    "HSAI": ("2525.HK", 76.0),         # the founders and Xiaomi 19%
    "HTHT": ("1179.HK", 60.0),         # Ji, Zhao and Trip.com 38%
    "KC": ("3896.HK", 56.0),           # Kingsoft and Xiaomi 43%
    "LPL": ("034220.KS", 62.0),        # LG Electronics 37%
    "LTM": ("LTM.SN", 75.0),           # Delta, Qatar Airways and the Cueto family 26%
    "LU": ("6623.HK", 26.0),           # Ping An and Tun Kung 74%
    "MT": ("MT.AS", 55.0),             # the Mittal family 45%
    "NTES": ("9999.HK", 55.0),         # Ding 45%
    "PAC": ("GAPB.MX", 65.0),          # the Diez family, Aena, Gallardo and Sanchez Navarro 35%
    "PAM": ("PAMP.BA", 73.0),          # its managers 22%
    "PHG": ("PHIA.AS", 81.0),          # Exor 19%
    "RDY": ("DRREDDY.NS", 72.0),       # the founding family 27%
    "SBS": ("SBSP3.SA", 67.0),         # the state of Sao Paulo and Equatorial 33%
    "SID": ("CSNA3.SA", 48.0),         # Vicunha and the companies of its families 52%
    "SKHY": ("000660.KS", 80.0),       # SK Square 20%
    "STM": ("STMPA.PA", 72.0),         # France and Italy 28%
    "SUZ": ("SUZB3.SA", 54.0),         # the Feffer family 49%
    "TEF": ("TEF.MC", 67.0),           # the state, CriteriaCaixa and STC 30%
    "TIMB": ("TIMS3.SA", 31.0),        # Telecom Italia 68%
    "TS": ("TEN.MI", 32.0),            # San Faustin 69%
    "TV": ("TLEVISACPO.MX", 48.0),     # Azcarraga, two managers, the staff's trust, Fintech and Tricio 47%
    "UGP": ("UGPA3.SA", 59.0),         # Ultra and Parth 33%, and 4% bought back
    "VIV": ("VIVT3.SA", 22.0),         # Telefonica 77%
    "VOD": ("VOD.L", 85.0),            # e& 16%
    "WRD": ("0800.HK", 69.0),          # Yutong, Renault and Nissan, Uber, the founders and Bosch 29%
    "YPF": ("YPFD.BA", 48.0),          # the state 51%
    "CIB": (None, 75.0),               # SURA 25%; FMP says 0%, at home 37%
    "GRFS": (None, 81.0),              # the Grifols families 19%; 1% and 30%
    "KSPI": (None, 57.0),              # its two founders 43%; 20% and 77%
    "WB": (None, 37.0),                # Sina and Alibaba 63%; 0% and 37%
    "ZTO": (None, 57.0),               # Lai and two other founders 42%; 1% and 30%
}
#: A percentage further from that, in points, is not believed. The US rows are about 15 away, or more.
_HOME_NEAR = 10.0
#: How long the home listing's percentage does before it is read again, and how long an answer without one
#: that fits the large owners.
_HOME_READ_SECONDS = 86_400
_HOME_RETRY_SECONDS = 600

_MAX_ROWS = 5_000
#: How long a remembered row still stands in for a read that failed.
_STANDS_IN_SECONDS = 2 * 86_400
#: A stamp further ahead than this is not a date FMP can have refreshed the row on.
_CLOCK_SKEW = timedelta(days=1)


class _Reading(NamedTuple):
    row: Dict[str, Any]
    dated: Optional[datetime]  # FMP's own stamp; None when it sent none
    noted_at: float


_rows: Dict[str, _Reading] = {}


class _AtHome(NamedTuple):
    """What FMP said of the home listing of a company in `_HOME_LISTING`. The clock is the read, not FMP's
    stamp: FMP can send the same row for weeks."""
    percent: Optional[float] = None  # the last one that fits the large owners...
    read_at: float = -math.inf       # ...and when FMP sent it
    refused_at: float = -math.inf    # the last answer without one


_at_home: Dict[str, _AtHome] = {}


def _positive(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _key(symbol: Any) -> str:
    return symbol.strip().upper() if isinstance(symbol, str) else ""


def _stamp(row: Mapping[str, Any]) -> Optional[datetime]:
    """FMP's own time of a row ("2026-12-27 03:11:30"), or None when it is not one."""
    raw = row.get("date")
    if not isinstance(raw, str):
        return None
    try:
        found = datetime.fromisoformat(raw.strip())
        if found.tzinfo is not None:
            found = found.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return found if found <= now + _CLOCK_SKEW else None


# ── One reading ────────────────────────────────────────────────────────


async def read_float_row(fmp: Any, symbol: Any) -> Dict[str, Any]:
    """FMP's shares-float row of ``symbol`` (``fmp.get_shares_float``), for every reader. At a company of
    `_HOME_LISTING` with the percentage of its home listing. Where that one is needed and its read failed,
    the answer is a failed read which still has the share count, so a page that keeps its build for a day
    does not keep this one. Where FMP has none that fits the large owners it is FMP's own row, to be
    remembered: `newest_float_row` shows no float of it."""
    key = _key(symbol)
    home, _ = _HOME_LISTING.get(key, (None, None))
    if home is None:
        return await fmp.get_shares_float(symbol)
    row, answered = await asyncio.gather(fmp.get_shares_float(symbol), _ask_at_home(fmp, key))
    told = _as_at_home(key, row)
    if told is row or told["freeFloat"] is not None:
        return told
    if answered:
        return row
    failed = FMPClient.SharesFloatAfterFailure(f"{home} could not be read")
    failed.update(told)
    return failed


async def _ask_at_home(fmp: Any, key: str) -> bool:
    """Read the home listing's percentage: once a day, or ten minutes after an answer without one that fits
    the large owners. False when the read failed: the next reader asks again."""
    now, known = time.time(), _at_home.get(key, _AtHome())
    if 0 <= now - known.read_at < _HOME_READ_SECONDS or 0 <= now - known.refused_at < _HOME_RETRY_SECONDS:
        return True
    home, real = _HOME_LISTING[key]
    row = await fmp.get_shares_float(home)
    if getattr(row, "fetch_failed", False):
        return False
    percent, now = _positive(row.get("freeFloat")), time.time()
    if percent is not None and abs(percent - real) <= _HOME_NEAR:
        _at_home[key] = _AtHome(percent, now)
    else:
        _at_home[key] = known._replace(refused_at=now)
        logger.warning("[float-home-refused] %s: FMP says %r%% of %s are free, and its large owners leave about "
                       "%s%%. Not used: look them up again, or the listing's new name, and put _HOME_LISTING "
                       "right", key, row.get("freeFloat"), home, real)
    return True


def _percent_at_home(key: str) -> Optional[float]:
    known = _at_home.get(key, _AtHome())
    return known.percent if 0 <= time.time() - known.read_at < _STANDS_IN_SECONDS else None


def _as_count(shares: float) -> Optional[int]:
    return round(shares) if math.isfinite(shares) else None


def _put_right(key: str, row: Dict[str, Any], company: Optional[float] = None) -> Dict[str, Any]:
    """FMP's ``row`` as every reader gets it: a copy where something in it is wrong, else the same object.
    Twice changes nothing: a page's stored row comes back here."""
    row = counts_in_full(key, row, company)
    for repair in (_in_one_unit, _as_at_home, _in_us_shares):
        row = repair(key, row)
    return row


def counts_in_full(symbol: Any, row: Dict[str, Any], company: Optional[float] = None) -> Dict[str, Any]:
    """``row`` of a company in `_ROW_COUNTS_TOO_LOW` with both of its counts in full, as a copy; the same
    object where FMP has put it right, and at every other company but one whose US share has changed
    (`_in_us_shares`: its row can be of before). ``company``: as in `newest_float_row`.

    Where the total fits neither, nobody knows what the row counts, and it has no counts. Nor where FMP's
    count of today is itself so many times the paper's: then that one can be wrong. The free shares
    are put right with it only where they then are about as much of the company as on that day. Else FMP can
    have put them right already, and the row has none. Nor has one with the right total whose free shares
    would fit that day if they were too low still. The percentage tells nothing: FMP works it out of the two."""
    key = _key(symbol)
    if key not in _ROW_COUNTS_TOO_LOW:
        whole = get_company_shares_service().peek(key)
        return row if whole is None or whole.changed is None else _in_us_shares(key, row)
    times, by_paper, percent = _ROW_COUNTS_TOO_LOW[key]
    there = company or get_company_shares_service().last_count(key) or by_paper
    total, sent = (_positive(row.get(k)) or 0.0 for k in ("outstandingShares", "floatShares"))
    if not total and not sent:
        return row
    factor = next((n for n in (1.0, times) if _about(total * n, there)), None)
    if factor is None or (factor == times and _about(there, by_paper * times)):
        _say_unknown(key, str(row.get("outstandingShares")), str(row.get("floatShares")))
        return {**row, "outstandingShares": None, "floatShares": None}
    total, free = total * factor, sent * factor
    usual = total * percent / 100
    if free > total or (sent and not _about(free, usual) and (factor == times or _about(sent * times, usual))):
        _say_unknown(key, str(row.get("outstandingShares")), str(row.get("floatShares")))
        return {**row, "outstandingShares": _as_count(total), "floatShares": None, "freeFloat": None}
    if factor == 1.0:
        return row
    return {**row, "outstandingShares": _as_count(total), "floatShares": _as_count(free) if free else None}


def _about(count: float, expected: float) -> bool:
    return expected / _TOTAL_NEAR < count < expected * _TOTAL_NEAR


@lru_cache(maxsize=100)
def _say_unknown(key: str, total: str, free: str) -> None:
    """Once for each row: every page that is opened asks."""
    logger.warning("[float-counts-unknown] %s: FMP's row counts %s shares and %s free ones. Nobody can tell which of "
                   "the two is right and which %s times too low, so what is not known is not shown. Look the "
                   "company up again and put _ROW_COUNTS_TOO_LOW right", key, total, free,
                   _ROW_COUNTS_TOO_LOW[key][0])


def _in_one_unit(key: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """``row`` with its float counted in the same shares as the company, as a copy, or without a float
    where nobody can tell; the same object when nothing speaks against it."""
    percent = _positive(row.get("freeFloat"))
    if percent is None:
        return row
    times, real = _FLOAT_UNITS.get(key, (1.0, None))
    if real is None:
        known = percent > _OTC_DOUBTED or not _OTC_US_SHARE.fullmatch(key)
    else:
        times = min((1.0, times), key=lambda n: abs(percent * n - real))
        known = abs(percent * times - real) <= _FLOAT_NEAR
    if not known:
        return {**row, "freeFloat": None, "floatShares": None}
    if times == 1.0:
        return row
    free = _positive(row.get("floatShares"))
    return {**row, "freeFloat": min(percent * times, 100.0),
            "floatShares": _as_count(free * times) if free is not None else None}


def _as_at_home(key: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """``row`` of a company in `_HOME_LISTING` with the percentage of its home listing, as a copy; else the
    same object. While nobody knows that one, the row's own percentage stands if it fits the large owners:
    FMP has put it right, or it is the one from home out of a page's stored answer. If not, there is no
    float. The known one goes first, because the stored one can be yesterday's, and every screen has to
    show the same. The free shares move with the percentage, so they stay US shares."""
    _, real = _HOME_LISTING.get(key, (None, None))
    if real is None:
        return row
    percent, free = _positive(row.get("freeFloat")), _positive(row.get("floatShares"))
    if percent is None and free is None:
        return row
    fits = percent is not None and abs(percent - real) <= _HOME_NEAR
    told = _percent_at_home(key) or (percent if fits else None)
    if told is None:
        return {**row, "freeFloat": None, "floatShares": None}
    if told == percent:
        return row
    return {**row, "freeFloat": told,
            "floatShares": (_as_count(free * told / percent)
                            if free is not None and percent is not None else None)}


def _in_us_shares(key: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """``row`` on the company's own count, as a copy, where FMP counts its US shares wrong; else the
    same object. FMP's percentage is kept, not its two counts, which need not even fit each other:
    Sumitomo Mitsui's 99.95% were 3.87B of 7.58B shares, beside the 6.38B there are. Four companies
    are the other way round (`_FLOAT_COUNTS_US_SHARES`)."""
    whole, counted = get_company_shares_service().peek(key), row.get("outstandingShares")
    if whole is None or not whole.us_shares or not row or whole.already_in(counted) or (
            same_count(counted, whole.total) and not whole.describes(counted)):
        return row
    free, percent = _positive(row.get("floatShares")), _positive(row.get("freeFloat"))
    if key in _FLOAT_COUNTS_US_SHARES and free is not None and free <= whole.total:
        return {**row, "outstandingShares": round(whole.total), "freeFloat": free / whole.total * 100}
    return {**row, "outstandingShares": round(whole.total), "floatShares": (
        round(whole.total * percent / 100) if percent is not None and percent <= 100 else None)}


def newest_float_row(symbol: Any, row: Any = None, company: Optional[float] = None) -> Dict[str, Any]:
    """The newest shares-float row known for ``symbol``: the caller's own ``row`` (which can come
    out of a day-old bundle), or one another screen has read since. Remembers ``row``. ``company``: its
    `company_count`, from a caller that has not asked `CompanySharesService` about it.

    Another screen's row wins only when both are dated and its date is later, or when the caller
    has no float at all (a failed read). A failed, empty or zero float is never remembered."""
    key = _key(symbol)
    mine = row if isinstance(row, dict) else {}
    return _put_right(key, _newest(key, mine), company) if key else mine


def _newest(key: str, mine: Dict[str, Any]) -> Dict[str, Any]:
    known = _rows.get(key)
    if _positive(mine.get("floatShares")) is None:
        return _remembered(key, _STANDS_IN_SECONDS) or mine
    dated = _stamp(mine)
    if known is not None:
        if known.dated is not None and dated is not None and known.dated > dated:
            return known.row
        if known.dated == dated and known.row == mine:
            return known.row  # the same row again: it does not become younger by being shown
    _rows.pop(key, None)
    _rows[key] = _Reading(dict(mine), dated, time.time())
    while len(_rows) > _MAX_ROWS:
        _rows.pop(next(iter(_rows)))
    return mine


def remembered_float_row(symbol: Any, max_age_seconds: float) -> Optional[Dict[str, Any]]:
    """The row in memory for a reader that has none, while it was noted within
    ``max_age_seconds``; else None, and the caller reads FMP."""
    key = _key(symbol)
    row = _remembered(key, max_age_seconds)
    return None if row is None else _put_right(key, row)


def _remembered(key: str, max_age_seconds: float) -> Optional[Dict[str, Any]]:
    known = _rows.get(key)
    if known is None or not 0 <= time.time() - known.noted_at < max_age_seconds:
        return None
    return known.row


# ── One rule ───────────────────────────────────────────────────────────


def company_count(*rows: Any) -> Optional[float]:
    """The company's own share count, from the first of ``rows`` (a quote, a profile) that shows
    one: every class of a repaired row, else what FMP built the row's market cap on. None when no
    row has both a cap and a price."""
    for row in rows:
        count = _positive(shares_beside_cap(row, None)) or row_count(row)
        if count is not None:
            return count
    return None


def counts_far_fewer(outstanding: Any, company: Any) -> bool:
    """Does the row count less than two thirds of the company's shares? Not wrong by itself: a
    second class can be unlisted. A caller needs a second sign that the row is an old one."""
    counted, whole = _positive(outstanding), _positive(company)
    return counted is not None and whole is not None and counted < whole * _COUNT_KNOWN


def ownership_count(shares: Any, percent: Any) -> Optional[float]:
    """The share count behind "``shares`` are ``percent`` % of the company"."""
    held, share = _positive(shares), _positive(percent)
    return held / share * 100.0 if held is not None and share is not None else None


def filed_count(summary: Any) -> Tuple[Optional[float], Optional[str]]:
    """(the company's shares on a 13F day as FMP counts them, that day), from FMP's summary of a
    quarter's 13F filings: a row, or the list with it."""
    row = summary[0] if isinstance(summary, (list, tuple)) and summary else summary
    row = row if isinstance(row, dict) else {}
    return ownership_count(row.get("numberOf13Fshares"), row.get("ownershipPercent")), row.get("date")


def filed_percentages(symbol: Any, rows: Any) -> Any:
    """FMP's 13F ``rows`` (a quarter's summary, its list of holders) of a company whose US share has changed
    (`RATIO_CHANGES`). FMP divides by a count of its own. Where that is not one of the row's day, the percentage is
    worked out again: the filed shares over the US shares there were then. Every other company's as they came.

    Lufax's funds held "137.6%" of a twentieth of it, and the page, which divided the shares of September by the
    tenth there are today, said 68.8% for 6.9% (2027-01-02). While nobody knows how many there are (SEC cannot be
    read, or FMP's own count is near none it can have) no percentage is known, and there is no total of the filed
    shares either: a reader would work one out of it."""
    change = RATIO_CHANGES.get(_key(symbol))
    if change is None:
        return rows
    if isinstance(rows, (list, tuple)):
        return [filed_percentages(symbol, row) for row in rows]
    if not isinstance(rows, dict):
        return rows
    whole, day = get_company_shares_service().peek(symbol), rows.get("date")
    # That of the quarter before is FMP's too, and nothing beside it says how many shares it was.
    right: Dict[str, Optional[float]] = {"lastOwnershipPercent": None}
    if whole is None or whole.changed is None or not isinstance(day, str):
        right.update(dict.fromkeys(("ownershipPercent", "ownership", "numberOf13Fshares")))
    else:
        then = change.since / change.before if day < change.day.isoformat() else 1.0
        for percent, shares in (("ownershipPercent", "numberOf13Fshares"), ("ownership", "sharesNumber")):
            held = _positive(rows.get(shares))
            if whole.unit(ownership_count(held, rows.get(percent))) != then:
                right[percent] = round(held / (whole.total * then) * 100, 4) if held else None
    return {**rows, **{key: value for key, value in right.items() if key in rows}}


def same_count(counted: Any, company: Any) -> bool:
    """Do two share counts say the same about the company's size? A tenth apart is normal."""
    base, whole = _positive(counted), _positive(company)
    return base is not None and whole is not None and (
        whole * _OWNERSHIP_COUNT_KNOWN <= base <= whole / _OWNERSHIP_COUNT_KNOWN)


def ownership_scale(counted: Any, company: Any, split_factor: Any = 1.0) -> Optional[float]:
    """What an ownership percentage of an earlier day is multiplied by to be a share of the
    company as it is today, or None when it stays as the source states it.

    ``counted`` is the count the source divided by (`ownership_count`), ``company`` the company's
    own (`company_count`), ``split_factor`` how many of today's shares one share of that day is.
    FMP divides a 13F holding by a count of its own, now and then a much older one: NuScale's
    largest holder read 17.1% on 28M of its 411M shares (2026-12-31).

    Only a count that is too SMALL is replaced: a source that states a little too little is left
    alone. Shares and count from before a split are right together, so they are compared in
    today's shares. A count that already fits the company's is not touched by a split either: the
    company's own can be a day behind it. Anything unknown changes nothing."""
    base, whole, factor = _positive(counted), _positive(company), _positive(split_factor)
    if base is None or whole is None or factor is None:
        return None
    if same_count(base, whole) or base * factor >= whole * _OWNERSHIP_COUNT_KNOWN:
        return None
    return base * factor / whole


def float_problem(
    float_shares: Any, outstanding: Any, *, company: Any = None, percent: Any = None,
) -> Optional[str]:
    """Why a float row cannot be used, or None when nothing speaks against it.

    ``outstanding`` is the row's own share count, ``company`` the company's (`company_count`),
    ``percent`` the short interest worked out on this float. An unknown count proves nothing."""
    free, counted = _positive(float_shares), _positive(outstanding)
    if counted is None:
        return None
    if free is not None and free > counted * _FLOAT_OVER_COMPANY:
        return FLOAT_ABOVE_COMPANY
    if free is not None and free < counted * _FLOAT_LEAST_SHARE:
        return FLOAT_TOO_SMALL
    high = _positive(percent)
    if high is not None and high >= _HIGH_PERCENT and counts_far_fewer(counted, company):
        return OLD_SHARE_COUNT
    return None


def _raw_percent(short_interest: Any, float_shares: Any) -> Optional[float]:
    """Shares sold short ÷ the float × 100, before anything is refused."""
    si = short_interest if isinstance(short_interest, dict) else {}
    shorted, free = _positive(si.get("shares_short")), _positive(float_shares)
    return round(shorted / free * 100, 2) if shorted is not None and free is not None else None


def float_row_problem(row: Any, short_interest: Any, company: Any = None) -> Optional[str]:
    """`float_problem` for one shares-float row and the short interest shown beside it."""
    row = row if isinstance(row, dict) else {}
    free = row.get("floatShares")
    return float_problem(free, row.get("outstandingShares"), company=company,
                         percent=_raw_percent(short_interest, free))


def short_percent_of_float(
    short_interest: Any, float_shares: Any, key_metrics: Any = None,
    *, outstanding: Any = None, company: Any = None,
) -> Optional[float]:
    """Short interest as a % of the public float, for Home, the stock page, Ask Cay AI and the
    report. Pure.

    1. ``shares_short`` (FINRA / Nasdaq) ÷ ``float_shares`` × 100, rounded to 2 dp, when both are
       positive, unless it passes 100% or the float cannot be right (`float_problem`, with the
       float row's own ``outstanding`` and the ``company``'s count);
    2. else the source's own pre-computed ``short_percent_of_float``, when it is above 0 and at
       most 100;
    3. else, only when nothing was worked out in 1, FMP key metrics' ``shortPercentOutstanding`` /
       ``shortPercentFloat`` (a fraction below 1 is scaled to a percent) — rarely present on the
       stable API.
    None when none applies: the screens then say "N/A" or leave the row out."""
    worked = _raw_percent(short_interest, float_shares)
    if (worked is not None and worked <= _PERCENT_MAX
            and float_problem(float_shares, outstanding, company=company, percent=worked) is None):
        return worked

    si = short_interest if isinstance(short_interest, dict) else {}
    own = _positive(si.get("short_percent_of_float"))
    if own is not None and own <= _PERCENT_MAX:
        return round(own, 2)
    if worked is not None:
        return None

    metrics = key_metrics[0] if isinstance(key_metrics, (list, tuple)) and key_metrics else {}
    if not isinstance(metrics, dict):
        return None
    listed = _positive(metrics.get("shortPercentOutstanding") or metrics.get("shortPercentFloat"))
    if listed is None:
        return None
    percent = listed * 100 if listed < 1 else listed
    return percent if percent <= _PERCENT_MAX else None
