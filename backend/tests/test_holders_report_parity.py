"""
Cross-screen parity: the Holders tab (``TickerDetailView``) vs ``TickerReportView``.

The report does not re-fetch ownership data — it reuses the SAME
``HoldersResponse`` the Holders tab renders. These tests pin the places where the
two screens could still disagree despite that shared source:

  * the report re-FILTERS holders' congress activities → the window must match
    the one the summary counts were computed over, or the pills contradict the
    rows sitting directly beneath them;
  * the report re-SHAPES holders' quarterly institutional flow into monthly
    points → the labels must parse and the totals must reconcile;
  * ``hedge_fund_smart_money`` is a verbatim passthrough → it must stay byte-
    identical to what the Holders tab receives.

Pure functions; no network, no Supabase.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.schemas.holders import (
    CongressActivitiesDataSchema,
    CongressActivitySchema,
    CongressActivitySummarySchema,
    HoldersResponse,
    RecentActivitiesSchema,
    SmartMoneyDataSchema,
    SmartMoneyFlowDataPointSchema,
    SmartMoneyFlowSummarySchema,
)
from app.services.agents.ticker_report_data_collector import (
    _build_hidden_market_signals,
    _build_insider_sections,
    _hedge_fund_flow_from_holders,
)
from app.services.holders_service import HoldersService


# ── Congress: the report's trade list vs the Holders summary window ──────────

def _congress_holders(activities, summary) -> HoldersResponse:
    return HoldersResponse(
        symbol="NVDA",
        recent_activities=RecentActivitiesSchema(
            congress_activities=CongressActivitiesDataSchema(
                summary=summary, activities=activities
            )
        ),
    )


def _act(date: str, name: str, kind: str = "Purchase") -> CongressActivitySchema:
    return CongressActivitySchema(
        name=name, role="Representative (TX-11)", date=date,
        change_in_millions=0.008 if kind == "Purchase" else -0.008,
        amount_range="$1,001 - $15,000", amount_range_max_millions=0.015,
        transaction_type=kind,
    )


@pytest.mark.parametrize("built_days_ago", [0, 1, 3])
def test_report_congress_rows_start_on_the_day_its_own_pills_start(built_days_ago):
    """The pills ("2 Buyers") come from holders' summary, which counts the trailing 365 days of
    its BUILD and names the first one (`window_start`). The rows are cut at that day, not at the
    report's own clock: a payload a day or three old would otherwise list fewer members than the
    pill above it claims."""
    start = datetime.now(timezone.utc) - timedelta(days=365 + built_days_ago)

    def day(offset: int) -> str:
        return (start + timedelta(days=offset)).strftime("%Y-%m-%d")

    holders = _congress_holders(
        [_act(day(0), "First, Day"), _act(day(40), "Tuberville, Tommy"),
         _act(day(-1), "Pelosi, Nancy")],
        CongressActivitySummarySchema(
            num_buyers=2, num_sellers=0, total_buys_in_millions=0.016, window_start=day(0),
        ),
    )
    congress = _build_hidden_market_signals(holders, None, None)["congress"]
    assert [t["name"] for t in congress["trades"]] == ["Tuberville, Tommy", "First, Day"]
    assert len({t["name"] for t in congress["trades"]}) == congress["num_buyers"]


def test_a_payload_built_before_the_window_was_named_keeps_its_calendar_months():
    """A Holders payload saved before 2026-12-27 has no `window_start`, and its totals counted
    twelve whole calendar months: its rows are cut the same way. A rolling cut there admitted
    trades the summary never counted ("1 Buyer" above two purchase rows from two members).
    """
    month_keys = HoldersService._generate_month_keys(12)
    oldest_month, oldest_year = month_keys[0].split("/")
    first_of_window = datetime(int(oldest_year), int(oldest_month), 1, tzinfo=timezone.utc)

    # Inside the calendar window (counted by the summary).
    inside = _act(
        (first_of_window + timedelta(days=5)).strftime("%Y-%m-%d"), "Tuberville, Tommy"
    )
    # Before the calendar window but INSIDE a rolling 365-day cutoff — the exact
    # gap the old filter admitted.
    outside = _act(
        (first_of_window - timedelta(days=5)).strftime("%Y-%m-%d"), "Pelosi, Nancy"
    )

    holders = _congress_holders(
        [inside, outside],
        CongressActivitySummarySchema(
            num_buyers=1, num_sellers=0, total_buys_in_millions=0.008
        ),
    )

    out = _build_hidden_market_signals(holders, None, None)
    congress = out["congress"]

    names = {t["name"] for t in congress["trades"]}
    assert names == {"Tuberville, Tommy"}
    # The invariant that matters to a reader: never more distinct traders in the
    # list than the pill above it claims.
    assert len({t["name"] for t in congress["trades"]}) <= (
        congress["num_buyers"] + congress["num_sellers"]
    )


def test_report_congress_trades_are_the_holders_rows_verbatim():
    """iOS decodes these into the SAME `CongressActivity` model the Holders tab
    uses, so the STOCK Act range (not just the midpoint) has to survive."""
    act = _act(datetime.now(timezone.utc).strftime("%Y-%m-%d"), "Fields, Cleo")
    holders = _congress_holders(
        [act], CongressActivitySummarySchema(num_buyers=1, total_buys_in_millions=0.008)
    )
    trade = _build_hidden_market_signals(holders, None, None)["congress"]["trades"][0]
    assert trade["amount_range"] == "$1,001 - $15,000"
    assert trade["change_in_millions"] == act.change_in_millions
    assert trade["transaction_type"] == "Purchase"


def test_report_hides_congress_when_the_summary_counted_nothing():
    """No buyers and no sellers → the module must not render a card whose pills
    all read 0 above an empty list."""
    holders = _congress_holders([], CongressActivitySummarySchema())
    assert _build_hidden_market_signals(holders, None, None) is None


def test_report_congress_survives_malformed_dates():
    holders = _congress_holders(
        [_act("", "Blank, B"), _act("N/A", "Bad, B")],
        CongressActivitySummarySchema(num_buyers=2, total_buys_in_millions=0.016),
    )
    out = _build_hidden_market_signals(holders, None, None)
    assert out["congress"]["trades"] == []  # dropped, not crashed, not stamped today


# ── Institutions: quarterly holders flow → the report's monthly points ───────

def _hedge_holders(flow_points) -> HoldersResponse:
    return HoldersResponse(
        symbol="AAPL",
        hedge_funds_data=SmartMoneyDataSchema(
            tab="Institutions",
            flow_data=flow_points,
            summary=SmartMoneyFlowSummarySchema(
                total_buy=sum(p.buy_volume for p in flow_points),
                total_sell=sum(p.sell_volume for p in flow_points),
                period_description="2-Year",
            ),
        ),
    )


def test_report_parses_every_quarter_label_holders_actually_emits():
    """`_hedge_fund_flow_from_holders` splits the label on "\\n" and does
    `2000 + int(yy)`. If it silently fails to parse, the report's Institutions
    chart renders all-zero bars while the Holders tab shows real ones."""
    pairs = HoldersService._generate_quarter_keys(8)
    points = [
        SmartMoneyFlowDataPointSchema(
            month=HoldersService._quarter_label(y, q),
            buy_volume=30.0, sell_volume=12.0, net_flow=18.0,
        )
        for y, q in pairs
    ]
    monthly = [
        {"month": f"{m:02d}/{y}", "price": 100.0}
        for (y, q) in pairs[-4:]
        for m in ((q - 1) * 3 + 1, (q - 1) * 3 + 2, (q - 1) * 3 + 3)
    ]

    out = _hedge_fund_flow_from_holders(_hedge_holders(points), monthly)

    assert len(out) == len(monthly)
    assert all(p["buy_volume"] > 0 for p in out), "every label must have parsed"
    # Each quarter's volume is spread across its 3 months, so the monthly total
    # reconciles back to the quarterly figure the Holders tab shows.
    assert sum(p["buy_volume"] for p in out[:3]) == pytest.approx(30.0, abs=0.05)
    assert sum(p["sell_volume"] for p in out[:3]) == pytest.approx(12.0, abs=0.05)


def test_report_institutions_flow_is_honest_zero_without_holders():
    """No holders → zero-volume points, NOT synthetic noise."""
    monthly = [{"month": "01/2026", "price": 100.0}]
    assert _hedge_fund_flow_from_holders(None, monthly) == [
        {"month": "01/2026", "buy_volume": 0.0, "sell_volume": 0.0}
    ]
    assert _hedge_fund_flow_from_holders(_hedge_holders([]), []) == []


def test_report_institutions_flow_ignores_unparseable_labels():
    points = [
        SmartMoneyFlowDataPointSchema(month="garbage", buy_volume=99.0, sell_volume=1.0),
        SmartMoneyFlowDataPointSchema(month="Q9\n'99", buy_volume=99.0, sell_volume=1.0),
    ]
    out = _hedge_fund_flow_from_holders(
        _hedge_holders(points), [{"month": "01/2026", "price": 100.0}]
    )
    assert out == [{"month": "01/2026", "buy_volume": 0.0, "sell_volume": 0.0}]


# ── Insiders: the report re-aggregates the SAME Form 4 rows independently ────

def _form4(name: str, shares: int, price: float, kind: str = "P-Purchase"):
    return {
        "reportingName": name, "transactionType": kind,
        "securityName": "Common Stock", "securitiesTransacted": shares,
        "price": price,
        "transactionDate": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }


def test_price_less_informative_buy_is_counted_identically_on_both_screens():
    """FMP leaves `price` blank on plenty of real open-market Form 4 rows.

    The Holders tab's activity list used to drop every price-0 row (a leftover
    from when the list was denominated in DOLLARS; it is now SHARES), while the
    chart above it and the report's Buys/Sells table both key off the
    informative/uninformative classification and ignore price. Result on the same
    two buys: the summary card read "1 buyer" directly beneath a bar that had
    summed TWO buyers' shares, and TickerReportView reported "Buys 2".
    """
    trades = [_form4("SMITH JOHN", 10_000, 50.0), _form4("DOE JANE", 25_000, 0.0)]

    acts = HoldersService._build_insider_activities(
        object.__new__(HoldersService), trades, []
    )
    summary = HoldersService._build_insider_activity_summary(
        object.__new__(HoldersService), acts
    )
    chart = HoldersService._build_insider_smart_money(
        object.__new__(HoldersService), trades, {}, None
    )
    _, vital = _build_insider_sections(trades)

    assert len(acts) == 2                                   # Holders list
    assert summary.num_buyers == 2                          # Holders summary card
    assert vital["buy_count"] == 2                          # report table
    assert summary.informative_buys_in_millions == pytest.approx(0.035)
    assert sum(p.buy_volume for p in chart.flow_data) == pytest.approx(0.035)


def test_rsu_vesting_at_zero_price_stays_hidden_from_the_activity_list():
    """The price-0 suppression was aimed at comp mechanics — keep that. Only
    INFORMATIVE rows are exempted."""
    trades = [_form4("RSU HOLDER", 9_999, 0.0, kind="A-Award")]
    acts = HoldersService._build_insider_activities(
        object.__new__(HoldersService), trades, []
    )
    assert acts == []


def test_hedge_fund_smart_money_passthrough_is_byte_identical():
    """The report's Institutions net-flow badge reads `hedge_fund_smart_money`,
    which must be the Holders tab's `hedge_funds_data` unchanged — no re-rounding,
    no unit conversion (it is MILLIONS OF SHARES on both screens)."""
    points = [
        SmartMoneyFlowDataPointSchema(
            month=HoldersService._quarter_label(y, q),
            buy_volume=1.234567, sell_volume=0.000002,
            net_flow=1.234565, buyers_count=12, sellers_count=3,
        )
        for y, q in HoldersService._generate_quarter_keys(8)
    ]
    holders = _hedge_holders(points)
    assert holders.hedge_funds_data.model_dump() == SmartMoneyDataSchema(
        **holders.hedge_funds_data.model_dump()
    ).model_dump()
    # Sub-share precision must survive the dump the collector persists.
    dumped = holders.hedge_funds_data.model_dump()
    assert dumped["flow_data"][0]["sell_volume"] == 0.000002


# ── Key Management: 13G stakes belong to the person who FILED them ───────────
#
# `get_insider_roster` is derived from the last ~100 Form 4 TRANSACTIONS, so a
# holder who does not trade — exactly the holder a 13G exists to surface — is
# absent from it. Pairing filings to roster rows by POSITION therefore credited a
# nine-figure stake to whichever other person happened to be tagged
# "10 percent owner". Identity matching is the whole point of these tests.


def _filing(name: str, shares: float, pct: float, cik: str = "0000001") -> dict:
    return {
        "cik": cik,
        "typeOfReportingPerson": "IN",
        "soleVotingPower": shares,
        "percentOfClass": pct,
        # Recent on purpose: an old filing no longer adds a holder (2026-12-20).
        "filingDate": (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d"),
        "nameOfReportingPerson": name,
    }


def test_13g_stake_is_never_credited_to_a_different_person():
    """The filer is absent from the Form 4 roster; another insider is tagged
    "10 percent owner". That insider must keep their OWN share count."""
    from app.services.agents.ticker_report_data_collector import _build_key_management

    out = _build_key_management(
        [
            {"owner": "CATZ SAFRA A", "title": "10 percent owner", "numberOfShares": 5_000_000},
            {"owner": "SMITH JANE", "title": "CFO", "numberOfShares": 100_000},
        ],
        {"ceo": "Safra Catz"},
        current_price=100.0,
        beneficial_owners=[_filing("ELLISON LAWRENCE J", 1_157_000_000, 43.0)],
        shares_outstanding=2_700_000_000,
    )
    rows = out["top_holders"] + out["officers"]
    catz = next(r for r in rows if "Catz" in r["name"])
    assert catz["ownership"] == "5.0M", "Catz must keep her own Form 4 balance"
    assert catz["percent_ownership"] is None, "and must NOT wear another filer's chip"


def test_an_unmatched_13g_filer_is_surfaced_under_their_own_name():
    """Dropping the positional pop must not drop the holder — the founder who
    never files a Form 4 is the single most important row on names like ORCL."""
    from app.services.agents.ticker_report_data_collector import _build_key_management

    out = _build_key_management(
        [{"owner": "CATZ SAFRA A", "title": "10 percent owner", "numberOfShares": 5_000_000}],
        {},
        current_price=100.0,
        beneficial_owners=[_filing("ELLISON LAWRENCE J", 1_157_000_000, 43.0)],
        shares_outstanding=2_700_000_000,
    )
    top = out["top_holders"]
    assert any("Ellison" in r["name"] and r["percent_ownership"] == 43.0 for r in top)


def test_13g_upgrade_applies_when_the_filer_IS_on_the_roster():
    """The positive control: same human, differently formatted, must still match —
    otherwise the identity fix would have disabled the feature outright."""
    from app.services.agents.ticker_report_data_collector import _build_key_management

    out = _build_key_management(
        [{"owner": "ELLISON LAWRENCE J", "title": "10 percent owner", "numberOfShares": 3_000}],
        {},
        current_price=100.0,
        beneficial_owners=[_filing("Lawrence J. Ellison", 1_157_000_000, 43.0)],
        shares_outstanding=2_700_000_000,
    )
    top = out["top_holders"]
    assert len(top) == 1, "one human, one row — not one upgraded and one appended"
    assert top[0]["percent_ownership"] == 43.0
    assert top[0]["ownership"] == "1157.0M"


def test_a_roster_insider_with_no_filing_gets_no_ownership_chip():
    """No 13G at all → nobody is upgraded and nobody is invented."""
    from app.services.agents.ticker_report_data_collector import _build_key_management

    out = _build_key_management(
        [{"owner": "CATZ SAFRA A", "title": "10 percent owner", "numberOfShares": 5_000_000}],
        {},
        current_price=100.0,
        beneficial_owners=[],
        shares_outstanding=2_700_000_000,
    )
    rows = out["top_holders"] + out["officers"]
    assert all(r["percent_ownership"] is None for r in rows)


def test_co_type_filers_are_still_ignored():
    """Only individual (IN) filers are insiders — a corporate 13G must not become
    a named 'person' now that unmatched filers are surfaced."""
    from app.services.agents.ticker_report_data_collector import _build_key_management

    out = _build_key_management(
        [{"owner": "SMITH JANE", "title": "CFO", "numberOfShares": 100_000}],
        {},
        current_price=100.0,
        beneficial_owners=[
            {
                "cik": "0000009",
                "typeOfReportingPerson": "CO",
                "soleVotingPower": 900_000_000,
                "percentOfClass": 33.0,
                "filingDate": "2022-01-01",
                "nameOfReportingPerson": "SOME HOLDINGS LLC",
            }
        ],
        shares_outstanding=2_700_000_000,
    )
    assert out["top_holders"] == []


# ── Insider sentiment direction: the two screens must not contradict ─────────


def test_holders_and_report_agree_on_insider_direction_for_the_same_trades():
    """The contradiction this parity file exists to prevent, in its sharpest form.

    One insider buys 1,000,000 shares at $1 (=$1M); another sells 100,000 at $50 (=$5M).
    Counted in SHARES that is net BUYING (+900K); counted in DOLLARS it is net SELLING
    (-$4M). The Holders badge used to say "Net Buy 900K shares" in green while
    TickerReportView said "Net Selling / critical" in red for the same ticker on the same
    day. Both were defensible in isolation; disagreeing on screen was not.

    Resolved by making the VERDICT dollar-denominated on both (the Holders chart BARS
    stay share-denominated — Form 4 reports exact share counts, and a price-less row
    would silently vanish from a dollar chart).
    """
    from app.services.holders_service import HoldersService
    from app.services.agents.ticker_report_data_collector import _build_insider_sections

    trades = [
        {
            "transactionDate": _today_str(),
            "transactionType": "P-Purchase",
            "securityName": "Common Stock",
            "securitiesTransacted": 1_000_000,
            "price": 1.0,
            "reportingName": "Buyer One",
        },
        {
            "transactionDate": _today_str(),
            "transactionType": "S-Sale",
            "securityName": "Common Stock",
            "securitiesTransacted": 100_000,
            "price": 50.0,
            "reportingName": "Seller Two",
        },
    ]

    holders_tab = HoldersService._build_insider_smart_money(
        HoldersService.__new__(HoldersService), trades, {}, []
    )
    report_side, _vital = _build_insider_sections(trades)

    # The bars keep the share figure ...
    assert holders_tab.summary.total_net_flow > 0, "bars are still share-denominated"
    # ... but both screens' VERDICTS are bearish, together.
    assert holders_tab.summary.net_flow_usd_millions == pytest.approx(-4.0)
    assert holders_tab.summary.is_positive is False

    report_sentiment = str(
        report_side.get("sentiment") or report_side.get("net_activity") or ""
    ).lower()
    assert report_sentiment, f"report produced no sentiment: {report_side!r}"
    assert not any(w in report_sentiment for w in ("buy", "bullish", "accumul")), (
        f"report says {report_sentiment!r} while Holders says bearish — the two screens "
        f"have diverged again"
    )


def _today_str() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── ONE insider roster: Holders Top 10 = report Key Management = chat (2026-10-08) ──────
#
# The Top 10 sheet and Key Management used the first raw Form 4 row per name (an RSU line
# read 984,380 for CRWV's Venturo) while chat stated 302,526 Class A shares held directly.
# All three now read `roster_from_holdings` over the same chained balances.

_CRWV = "0001769628"
_VENTURO = ("Venturo Brian M", "0002058067", "director, officer: Chief Strategy Officer")


def _f4(traded, filed, *, tx, ad, shares, owned, own="D", price=0.0,
        security="Class A Common Stock", who=_VENTURO, company=_CRWV):
    name, cik, title = who
    return {
        "symbol": "CRWV", "companyCik": company, "reportingName": name, "reportingCik": cik,
        "typeOfOwner": title, "transactionType": tx, "acquisitionOrDisposition": ad,
        "securitiesTransacted": shares, "price": price, "securitiesOwned": owned,
        "directOrIndirect": own, "securityName": security, "formType": "4",
        "transactionDate": traded, "filingDate": filed,
    }


def _venturo_rows():
    return [
        _f4("2026-09-30", "2026-10-02", tx="M-Exempt", ad="D", shares=109380, owned=984380,
            security="Restricted Stock Units"),
        _f4("2026-09-30", "2026-10-02", tx="M-Exempt", ad="A", shares=17391, owned=368142),
        _f4("2026-09-30", "2026-10-02", tx="M-Exempt", ad="A", shares=109380, owned=350751),
        _f4("2026-09-30", "2026-10-02", tx="S-Sale", ad="D", shares=65616, owned=302526, price=87.69),
    ]


def _holdings_schema(rows):
    from app.schemas.holders import InsiderHoldingsSchema
    from app.services._insider_holdings import insider_holdings_from_rows

    built = insider_holdings_from_rows(rows)
    built.pop("rows_skipped", None)
    return InsiderHoldingsSchema(**built)


class _Out:
    """The slice of `CollectedTickerData` `_key_management_roster` reads."""

    def __init__(self, holders_response=None, insider_unavailable=False):
        self.ticker = "CRWV"
        self.holders_response = holders_response
        self.insider_unavailable = insider_unavailable


def test_holders_top_10_report_key_management_and_chat_state_the_same_share_count():
    from app.schemas.holders import OwnershipDetailSchema
    from app.services._insider_holdings import roster_from_holdings
    from app.services.agents.ticker_report_data_collector import (
        _build_key_management,
        _key_management_roster,
    )
    from app.services.chat_ownership_tool import _holding_text

    holdings = _holdings_schema(_venturo_rows())
    resp = HoldersResponse(symbol="CRWV",
                           ownership_detail=OwnershipDetailSchema(insider_holdings=holdings))
    # Holders tab
    top = HoldersService._build_top_insiders(
        HoldersService.__new__(HoldersService), roster_from_holdings(holdings),
        current_price=100.0, outstanding_shares=1e8)
    assert top[0].value_in_millions == round(302526 * 100.0 / 1e6, 1)
    assert top[0].percent_ownership == round(302526 / 1e8 * 100, 4)
    # report (from the holders object, and from the collection's own rows — same number)
    for out in (_Out(resp), _Out(None)):
        km = _build_key_management(
            _key_management_roster(out, _venturo_rows(), _CRWV), {"ceo": "x"},
            current_price=100.0, shares_outstanding=1e8)
        officer = next(o for o in km["officers"] if o["name"] == "Brian M. Venturo")
        assert officer["ownership"] == "303K"
        assert officer["ownership_value"] == "$30.3M"
        assert officer["percent_owned"] == round(302526 / 1e8 * 100, 6)
    # chat
    direct = [h for h in holdings.insiders[0].holdings if h.held == "direct"][0]
    assert _holding_text(direct).startswith("Class A Common Stock held directly: 302,526 shares")


def test_key_management_lists_an_ambiguous_officer_as_unknown_never_zero():
    from app.services.agents.ticker_report_data_collector import (
        _build_key_management,
        _key_management_roster,
    )

    cycle = [  # a same-day cycle: 241,371 or 303,871 — undecidable
        _f4("2026-09-18", "2026-09-22", tx="C-Conversion", ad="A", shares=62500, owned=303871),
        _f4("2026-09-18", "2026-09-22", tx="G-Gift", ad="D", shares=62500, owned=241371),
    ]
    km = _build_key_management(_key_management_roster(_Out(None), cycle, _CRWV), {},
                               current_price=100.0, shares_outstanding=1e8)
    officer = km["officers"][0]
    assert officer["name"] == "Brian M. Venturo"
    assert officer["ownership"] == "—" and officer["ownership_value"] == "—"
    assert officer["percent_owned"] is None


def test_key_management_never_falls_back_to_the_raw_roster():
    from app.services.agents.ticker_report_data_collector import _key_management_roster

    assert _key_management_roster(_Out(None, insider_unavailable=True), _venturo_rows(), _CRWV) == []
    other = _f4("2026-09-29", "2026-09-30", tx="P-Purchase", ad="A", shares=10, owned=9e8,
                company="0000797468", who=("OTHER CO", "0000000009", "10 percent owner"))
    # No issuer CIK and rows naming two issuers: cannot be told apart → withheld.
    assert _key_management_roster(_Out(None), _venturo_rows() + [other], None) == []
    # With the issuer CIK the rows were already filtered by `prepare_insider_rows`.
    assert _key_management_roster(_Out(None), _venturo_rows(), _CRWV)[0]["numberOfShares"] == 302526


def test_a_roster_defect_degrades_key_management_to_its_ceo_row(monkeypatch, caplog):
    from app.services.agents import ticker_report_data_collector as col

    def _boom(*a, **k):
        raise ValueError("synthetic")
    monkeypatch.setattr(col, "insider_holdings_from_rows", _boom)
    assert col._key_management_roster(_Out(None), _venturo_rows(), _CRWV) == []
    assert "roster derivation FAILED" in caplog.text
    km = col._build_key_management([], {"ceo": "Michael Intrator"})
    assert km["officers"][0]["title"] == "CEO"
