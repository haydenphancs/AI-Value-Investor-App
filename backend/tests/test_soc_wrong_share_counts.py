"""A share count FMP got wrong no longer reaches the payout card (2026-12-25, payload 23).

FMP multiplied some share counts of the big Canadian banks by the CAD to USD rate (about 0.72). The false 30%
fall in shares is covered in test_soc_preferred_dividends_and_share_glitches.py. Here: a second broken quarter
in a row, the historical market caps under the yield bars, and a year's dividend per share.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import date, datetime, timedelta

import pytest

from app.integrations.fmp import FMPClient, FMPUnavailableException
from app.services import corporate_actions_service as cas
from app.services import signal_of_confidence_service as sos
from app.services.signal_of_confidence_service import SignalOfConfidenceService as S

_ENDS = ["2024-04-30", "2024-07-31", "2024-10-31", "2025-01-31", "2025-04-30", "2025-07-31",
         "2025-10-31", "2026-01-31", "2026-04-30", "2026-07-31", "2026-10-31"]


# ── a collapsed count is measured from the last sound one ────────────────────

RIGHT, BROKEN, INFLATED, NO_EPS = (1_000, 1_000), (720, 1_000), (1_390, 1_000), (1_000, None)


def _refused(*rows, missing=()):
    """``rows``: a quarter each, (reported count, the count its EPS implies) in millions. ``{index: estimate}``"""
    quarters = [
        (end, f"row {i}", {"weightedAverageShsOut": count * 1e6, "eps": 2.0 if implied else 0.02,
                           "netIncome": (implied or 1_000) * 2e6})
        for i, (end, (count, implied)) in enumerate(zip(_ENDS, rows)) if i not in missing
    ]
    flagged, _ = S._judge_share_counts(quarters)
    return {_ENDS.index(end): glitch.estimate / 1e6 for end, glitch in flagged.items()}


@pytest.mark.parametrize("n", [1, 2, 3, 4])
@pytest.mark.parametrize("after", [[], [(990, 990)], [(990, 990), (985, 985)]])
def test_every_broken_quarter_in_a_row_is_refused_and_the_right_one_after_them_stands(n, after):
    """Against the quarter before, the second one looks flat: "shares down 30%" was back with the next report."""
    assert _refused(*[RIGHT] * 4, *[BROKEN] * n, *after) == {4 + k: pytest.approx(1_000) for k in range(n)}


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_the_right_counts_after_inflated_ones_stand(n):
    """An inflated count is no measure: the right ones after it would read as a collapse."""
    refused = _refused(RIGHT, RIGHT, *[INFLATED] * n, RIGHT, RIGHT)
    assert set(refused) <= set(range(2, 2 + n))


@pytest.mark.parametrize("implied, measured", [(905, True), (895, False), (1_095, True), (1_105, False)])
def test_a_measure_is_a_count_its_own_eps_puts_within_ten_percent(implied, measured):
    refused = _refused(*[(1_000, implied)] * 3, (720, implied))
    assert refused == ({3: pytest.approx(1_000)} if measured else {})


def test_a_refused_quarter_is_not_the_measure():
    """FMP's annual copy, 7% low: the count put in for the broken quarter must not be 7% low as well."""
    refused = _refused(RIGHT, RIGHT, (930, 1_000), NO_EPS, (700, 1_000))
    assert refused == {2: pytest.approx(1_000), 4: pytest.approx(1_000)}


def test_nothing_is_measured_across_a_missing_quarter():
    assert _refused(RIGHT, RIGHT, RIGHT, NO_EPS, BROKEN) == {4: pytest.approx(1_000)}
    assert _refused(RIGHT, RIGHT, RIGHT, NO_EPS, BROKEN, missing=[2]) == {}


def test_a_real_tender_is_the_new_measure():
    tender = (800, 800)
    assert _refused(RIGHT, RIGHT, tender, (576, 800)) == {3: pytest.approx(800)}
    assert _refused(RIGHT, RIGHT, tender, (576, 800), (790, 790)) == {3: pytest.approx(800)}


def test_a_count_its_own_eps_agrees_with_is_never_refused():
    """Its EPS moved with it, only by less than the count: 905M to 860M beside 1,000M to 845M."""
    assert _refused((1_000, 905), (1_000, 905), (845, 860)) == {}


@pytest.mark.parametrize("rec, sound", [
    ({"netIncome": 1_147e6, "bottomLineNetIncome": 829e6, "eps": 0.67}, True),
    ({"netIncome": 1_147e6, "eps": 0.67}, False),
    ({"bottomLineNetIncome": 829e6, "eps": 0.67}, True),
    ({"netIncome": 1_245e6 * 0.09, "eps": 0.09}, False),
    ({}, False),
])
def test_a_sound_count_is_judged_on_income_after_preferred_dividends(rec, sound):
    """Bank of Nova Scotia, January 2025: 1,245M shares reported; net income / EPS alone would say 1,712M."""
    assert S._agrees_with_own_eps(rec, 1_245e6) is sound


# ── market caps struck on a wrong count ──────────────────────────────────────

_CHART = _ENDS[-8:]
_CLOSE = 50.0


def _counts_behind(fmp, *, counts=None, now=1_000, closes=None):
    """The share count (M) behind each cap after the check, FMP's caps being close x ``fmp``."""
    caps = {end: None if c is None else _CLOSE * c * 1e6 for end, c in zip(_CHART, fmp)}
    counts = {end: None if c is None else c * 1e6 for end, c in zip(_CHART, counts or [1_000] * 8)}
    closes = {end: _CLOSE for end in _CHART} if closes is None else closes
    before = dict(caps)
    out = S._recounted_market_caps(caps, counts, closes, None if now is None else now * 1e6, "TEST")
    assert caps == before and list(out) == _CHART
    return [None if out[end] is None else out[end] / _CLOSE / 1e6 for end in _CHART]


@pytest.mark.parametrize("fmp", [
    [1_000] * 4 + [720] * 4,                                # Toronto-Dominion: wrong for a year
    [1_000] * 7 + [720],
    [500] + [1_000] * 7,
    [1_730] * 8,                                            # Berkshire's B shares: wrong all along
    [1_000, 720, 1_000, 1_390, 840, 1_160, 1_000, 280],
])
def test_a_cap_struck_on_a_wrong_count_is_rebuilt(fmp):
    assert _counts_behind(fmp) == [1_000] * 8


@pytest.mark.parametrize("kwargs, why", [
    ({"now": 2_000}, "today's cap counts other shares than the statements: an ADR, a second class"),
    ({"now": 700}, "today's cap counts other shares than the statements"),
    ({"now": None}, "no count behind today's cap"),
    ({"closes": {}}, "no closes"),
    ({"counts": [None] * 8}, "no counts"),
])
def test_a_cap_nothing_can_judge_is_left_alone(kwargs, why):
    fmp = [1_000] * 4 + [720] * 4
    assert _counts_behind(fmp, **kwargs) == fmp, why


@pytest.mark.parametrize("older", [500, 2_000])
def test_a_split_only_one_side_has_restated_is_no_wrong_count(older):
    fmp = [1_000] * 8
    assert _counts_behind(fmp, counts=[older] * 5 + [1_000] * 3) == fmp


@pytest.mark.parametrize("older, fmp", [(680, 490), (1_450, 800)])
def test_a_count_that_has_grown_or_shrunk_by_less_than_half_is_judged(older, fmp):
    counts = [older] * 4 + [1_000] * 4
    assert _counts_behind([fmp] * 4 + [1_000] * 4, counts=counts) == counts


@pytest.mark.parametrize("off, rebuilt", [(0.86, False), (0.84, True), (1.14, False), (1.16, True)])
def test_a_wrong_count_is_one_more_than_fifteen_percent_out(off, rebuilt):
    assert _counts_behind([1_000] * 7 + [1_000 * off])[-1] == pytest.approx(1_000 if rebuilt else 1_000 * off)


@pytest.mark.parametrize("now, kept", [(1_140, False), (1_160, True), (860, False), (840, True)])
def test_todays_count_vouches_within_fifteen_percent(now, kept):
    assert _counts_behind([1_000] * 7 + [720], now=now)[-1] == (720 if kept else 1_000)


def test_shares_issued_between_two_quarter_ends_are_no_wrong_count():
    """A quarter's average lags the day's count: the cap may already hold what the next average shows, or not yet."""
    counts = [1_000, 1_000, 1_000, 1_000, 1_300, 1_300, 1_300, 1_300]
    early, late = [1_000] * 3 + [1_300] * 5, [1_000] * 5 + [1_300] * 3
    assert _counts_behind(early, counts=counts, now=1_300) == early
    assert _counts_behind(late, counts=counts, now=1_300) == late


def test_a_quarter_whose_own_count_was_refused_takes_its_neighbours():
    counts = [1_000, 1_000, 1_000, None, 1_100, 1_150, 1_100, None]
    assert _counts_behind([1_000] * 3 + [720] * 5, counts=counts, now=1_100) == [
        1_000, 1_000, 1_000, 1_050, 1_100, 1_150, 1_100, 1_100]


def test_a_day_without_a_cap_or_a_close_stays_as_it_was():
    closes = {end: _CLOSE for end in _CHART if end != "2026-10-31"}
    assert _counts_behind([1_000] * 5 + [None, 720, 720], closes=closes) == [1_000] * 5 + [None, 1_000, 720]


@pytest.mark.parametrize("row, count", [
    ({"price": 80.56, "marketCap": 97_494.675846e6}, 1_210.2e6),
    ({"price": 80.56, "mktCap": 97_494.675846e6}, 1_210.2e6),
    ({"price": 0, "marketCap": 9e9}, None), ({"price": 80.56}, None), ({"marketCap": 9e9}, None),
    ({"price": float("nan"), "marketCap": 9e9}, None), ({}, None), (None, None),
])
def test_the_count_behind_todays_cap(row, count):
    assert S._shares_behind(row) == (None if count is None else pytest.approx(count, rel=1e-4))


# ── a year's dividend per share ──────────────────────────────────────────────

_FOUR = [1_490e6, 1_479e6, 1_521.8e6, 1_522.3e6]            # Scotiabank's 2026
_THREE = [141.2e6, 3_757.8e6, 1_935e6, 8e6]                 # Toronto-Dominion's 2026: a weekend moved two payments


def _per_share(annual, *, paid=_FOUR, counts=(1_000,) * 4, per_share=None):
    """``annual``: ``{year: the count (M) FMP divided the year by}``; 2026 is the year with quarters given."""
    rows = [{"date": f"{y}-10-31", "fiscalYear": y, "dividendPerShare": 4_500 / c if per_share is None else per_share}
            for y, c in sorted(annual.items(), reverse=True)]
    quarters = {"2026": [(None if c is None else c * 1e6, p) for c, p in zip(counts, paid)]}
    before = copy.deepcopy(rows)
    out = S._dividends_on_sound_counts(rows, {y: c * 1e6 for y, c in annual.items()}, quarters, "TEST")
    assert rows == before
    return {r["fiscalYear"]: pytest.approx(r["dividendPerShare"]) for r in out}


@pytest.mark.parametrize("wrong, kwargs", [
    (720, {}), (1_390, {}), (840, {}), (1_160, {}),
    (720, {"counts": (1_020, None, 1_000, 980)}), (1_390, {"counts": (1_020, None, 1_000, 980)}),
    (720, {"paid": [1_000e6, 1_000e6, 1_000e6, 1_490e6]}),
])
def test_a_year_divided_by_a_wrong_count_is_divided_by_its_quarters(wrong, kwargs):
    assert _per_share({"2025": 1_010, "2026": wrong}, **kwargs) == {"2025": 4_500 / 1_010, "2026": 4.5}


@pytest.mark.parametrize("paid", [_THREE, [1_500e6, None, 1_500e6, 1_500e6], [1_500e6, 0.0, 1_500e6, 1_500e6],
                                  [1_000e6, 1_000e6, 1_000e6, 1_510e6], [0.0] * 4])
def test_it_is_left_out_when_its_quarters_do_not_hold_four_like_payments(paid):
    """Three payments over the right count would show a cut that never happened."""
    assert _per_share({"2025": 1_010, "2026": 720}, paid=paid) == {"2025": 4_500 / 1_010}


def test_a_year_without_a_dividend_is_never_left_out():
    """It is the record that a payer stopped."""
    assert _per_share({"2025": 1_010, "2026": 720}, paid=[0.0] * 4, per_share=0.0) == {"2025": 0.0, "2026": 0.0}


@pytest.mark.parametrize("annual, kwargs, why", [
    ({"2025": 505, "2026": 500}, {}, "a split: every year is in the old shares, the quarters are not"),
    ({"2025": 2_020, "2026": 2_000}, {}, "the other way round"),
    ({"2026": 720}, {}, "no earlier year to vouch for the quarters"),
    ({"2025": 1_010, "2026": 860}, {}, "14% too low"),
    ({"2025": 1_010, "2026": 1_140}, {}, "14% too high"),
    ({"2025": 1_010, "2026": 720}, {"counts": (1_000,) * 3, "paid": _FOUR[:3]}, "three quarters"),
    ({"2025": 1_010, "2026": 720}, {"counts": (1_000, 1_000, None, None)}, "two counts known"),
])
def test_a_year_nothing_can_judge_is_left_alone(annual, kwargs, why):
    assert _per_share(annual, **kwargs) == {y: 4_500 / c for y, c in annual.items()}, why


def test_a_refused_year_does_not_vouch_for_the_next_one():
    rows = [{"date": f"{y}-10-31", "fiscalYear": y, "dividendPerShare": 6.25} for y in ("2026", "2025", "2024")]
    quarters = {y: [(1_000e6, p) for p in _FOUR] for y in ("2025", "2026")}
    annual = {"2024": 1_010e6, "2025": 720e6, "2026": 720e6}
    out = S._dividends_on_sound_counts(rows, annual, quarters)
    assert [round(r["dividendPerShare"], 4) for r in out] == [4.5, 4.5, 6.25]


# ── the two banks' cards, on FMP's own rows of 2026-12-25 ────────────────────

#: (period end, shares, net income, the same after preferred dividends, EPS, common dividends, preferred
#: dividends, buybacks, close in USD, FMP's market cap in USD); all but EPS and the close in millions.
_SCOTIABANK = [
    ("2024-04-30", 1223, 2066, 1943, 1.59, 1418, 0, 0, 45.90, 56135.7),
    ("2024-07-31", 1230, 1876, 1756, 1.43, 1424, 0, 0, 46.67, 57404.1),
    ("2024-10-31", 1238, 1642, 1521, 1.23, 1312, 121, 0, 51.49, 63332.7),
    ("2025-01-31", 1245, 1147, 829, 0.67, 1320, 122, 0, 51.17, 63706.65),
    ("2025-04-30", 1246, 1976, 1841, 1.48, 1456, 0, 0, 49.98, 62275.08),
    ("2025-07-31", 1244, 2447, 2291, 1.84, 1501, 0, 240, 55.61, 69178.84),
    ("2025-10-31", 1239, 2219, 2104, 1.70, 1361, 115, 655, 65.60, 81606.4),
    ("2026-01-31", 1235, 2287, 2155, 1.75, 1358, 132, 485, 74.72, 92951.68),
    ("2026-04-30", 1230, 2595, 2468, 2.01, 1479, 0, 642, 77.80, 70402.076),
    ("2026-07-31", 1223, 2909.469, 2779.404, 2.27, 1521.768, 0, 1011.511, 87.77, 79424.038),
    ("2026-10-31", 869.683, 2755.362, 2610.238, 2.16, 1522.305, 0, 1138.976, 93.76, 81747.159),
]
_TORONTO_DOMINION = [
    ("2024-04-30", 1762.8, 2564, 2374, 1.35, 1853, 0, 3876, 59.32, 104569.296),
    ("2024-07-31", 1747.8, -181, -250, -0.14, 1719, 0, 3953, 59.03, 89259.735),
    ("2024-10-31", 1512.108, 3635, 3442, 2.28, 1844, 0, 3435, 55.27, 96716.973),
    ("2025-01-31", 1749.9, 2793, 2707, 1.55, 1792, 0, 5124, 57.07, 99866.793),
    ("2025-04-30", 1740.5, 11129, 10929, 6.28, 2015, 0, 5718, 63.78, 111009.09),
    ("2025-07-31", 1716.7, 3336, 3248, 1.89, 1886, 0, 4856, 72.88, 125113.096),
    ("2025-10-31", 1716.7, 3280, 3089, 1.80, 1970, 0, 5637, 82.13, 101280.416),
    ("2026-01-31", 1680.3, 4049.369, 3948.21, 2.35, 141.222, 0, 5931.329, 93.49, 115289.25),
    ("2026-04-30", 1660.7, 4249.594, 4047.66, 2.43, 3757.756, 0, 5855.062, 107.70, 131585.383),
    ("2026-07-31", 1646, 4617.332, 4523.284, 2.75, 1934.977, 0, 7368.721, 119.92, 146515.498),
    ("2026-10-31", 1166.277, 4206.606, 3983.415, 2.45, 8.007, 0, 8145.984, 124.50, 146092.408),
]
#: (fiscal year, shares, net income, dividends, of them common, preferred), in millions.
_SCOTIABANK_YEARS = [
    ("2021", 1214, 9624, 4604, 4604, 233), ("2022", 1199, 9916, 5118, 5118, 260),
    ("2023", 1197, 7338, 5422, 5422, 0), ("2024", 1226, 7758, 5670, 5198, 472),
    ("2025", 1244, 7789, 5875, 5369, 506), ("2026", 876.835, 10245.832, 5841.573, 5841.573, 0),
]
_TORONTO_DOMINION_YEARS = [
    ("2021", 1817.7, 14298, 5555, 5555, 0), ("2022", 1810.5, 17429, 6665, 6665, 0),
    ("2023", 1822.5, 10634, 5825, 5825, 0), ("2024", 1758.8, 8842, 7160, 7160, 0),
    ("2025", 1716.7, 20538, 7663, 7663, 0), ("2026", 1183.227, 16629.677, 5677.336, 5677.336, 0),
]
_FULL = "historical-price-eod/full"
_FROM = "2021-08-23"                                        # 1,950 days before 2026-12-25


def _traded(day):
    """The last weekday up to ``day``: two of these quarters end on a Saturday."""
    end = date.fromisoformat(day)
    return (end - timedelta(days=max(0, end.weekday() - 4))).isoformat()


class _Upstream:
    """FMP behind the real client, so that merged requests count once. ``asked``: every (endpoint, first day);
    ``answers``: what one of them gets instead of the recorded rows."""

    def __init__(self, quarters, years, price, shares, *, ex_dividend="2026-10-06"):
        self.quarters, self.years, self.ex_dividend = quarters, years, ex_dividend
        self.quote = {"price": price, "marketCap": price * shares * 1e6}
        self.profile = {"symbol": "X", "currency": "USD", **self.quote}
        self.answers = {}
        self.asked = []

    def _rows(self, endpoint, params):
        m = 1e6
        if endpoint == "income-statement":
            return [{"date": d, "period": f"Q{i % 4 + 1}", "fiscalYear": str(int(d[:4])),
                     "reportedCurrency": "CAD", "weightedAverageShsOut": n * m, "netIncome": ni * m,
                     "bottomLineNetIncome": after * m, "eps": eps}
                    for i, (d, n, ni, after, eps, *_rest) in enumerate(self.quarters, start=1)][::-1]
        if endpoint == "cash-flow-statement" and params["period"] == "quarter":
            return [{"date": d, "reportedCurrency": "CAD", "commonDividendsPaid": -common * m,
                     "preferredDividendsPaid": -preferred * m, "netDividendsPaid": -(common + preferred) * m,
                     "commonStockRepurchased": -bought * m}
                    for d, _n, _ni, _after, _eps, common, preferred, bought, _close, _cap in self.quarters][::-1]
        if endpoint == "cash-flow-statement":
            return [{"date": f"{y}-10-31", "fiscalYear": y, "period": "FY", "reportedCurrency": "CAD",
                     "netIncome": ni * m, "netDividendsPaid": -net * m, "commonDividendsPaid": -common * m,
                     "preferredDividendsPaid": -preferred * m}
                    for y, _n, ni, net, common, preferred in self.years][::-1]
        if endpoint == "ratios":
            return [{"date": f"{y}-10-31", "fiscalYear": y, "period": "FY", "reportedCurrency": "CAD",
                     "dividendPerShare": net / n, "netIncomePerShare": ni / n}
                    for y, n, ni, net, *_rest in self.years][::-1]
        if endpoint == "historical-market-capitalization":
            return [{"date": _traded(q[0]), "marketCap": q[-1] * m} for q in self.quarters]
        if endpoint.startswith("historical-price-eod/"):
            days = {_traded(q[0]): q[-2] for q in self.quarters if q[0] >= params["from"]} | {"2026-10-06": 91.0}
            if endpoint == _FULL:
                return [{"date": d, "close": close} for d, close in days.items()]
            paid = 0.99 if endpoint.endswith("dividend-adjusted") else 1.0
            return [{"date": d, "adjClose": close * (1.0 if d >= self.ex_dividend else paid)}
                    for d, close in days.items()]
        if endpoint == "profile":
            return [self.profile]
        if endpoint == "key-metrics-ttm":
            return [{"marketCap": self.quote["marketCap"] * 1.38}]
        return []

    async def __call__(self, endpoint, params=None):
        request = (endpoint, (params or {}).get("from"))
        self.asked.append(request)
        await asyncio.sleep(0.01)                           # in flight for a moment, as a request is
        answer = self.answers[request] if request in self.answers else self._rows(endpoint, params or {})
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)

    async def get_quote(self, _symbol):
        return dict(self.quote)


class _Christmas2026(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 25, 12, tzinfo=tz)


@pytest.fixture
def service(monkeypatch):
    def make(upstream):
        client = FMPClient()
        client._make_request_impl = upstream
        monkeypatch.setattr(sos, "datetime", _Christmas2026)
        monkeypatch.setattr(cas, "get_fmp_client", lambda: client)
        monkeypatch.setattr(cas, "_cache", {})
        monkeypatch.setattr(cas, "_window_is_closed", lambda _to: False)
        svc = S.__new__(S)
        svc.fmp, svc.price = client, upstream
        return svc
    return make


@pytest.fixture
def card(service):
    async def build(upstream):
        response, _stamp, degraded = await service(upstream)._build_signal_of_confidence("X")
        assert degraded == []
        return response
    return build


def _scotiabank(**kwargs):
    return _Upstream(_SCOTIABANK, _SCOTIABANK_YEARS, 80.56, 1210.2, **kwargs)


def _yields(response, kind):
    return [getattr(p, f"{kind}_yield") for p in response.data_points]


@pytest.mark.asyncio
async def test_bank_of_nova_scotias_card(card):
    """The last three bars read 5.87 / 5.22 / 5.21 and 2.08 / 2.55 / 2.91, 2026 paid C$6.66 a share, up 75.7%."""
    response = await card(_scotiabank())
    assert _yields(response, "dividend") == pytest.approx([6.23, 6.41, 5.85, 5.01, 4.42, 4.32, 3.86, 3.77], abs=0.011)
    assert _yields(response, "buyback") == pytest.approx([0, 0, 0.25, 0.79, 1.08, 1.53, 1.89, 2.10], abs=0.011)
    info = response.dividend_info
    assert (info.dividend_per_share, info.dividend_per_share_year) == (pytest.approx(4.773, abs=0.001), "2026")
    assert [round(d.per_share, 2) for d in info.annual_dividends] == [3.79, 4.27, 4.53, 4.24, 4.32, 4.77]
    assert (info.dividend_growth_pct, info.dividend_growth_years) == (pytest.approx(25.9, abs=0.1), 5)
    assert response.summary.share_count_change == pytest.approx(-1.77, abs=0.01)


@pytest.mark.asyncio
async def test_toronto_dominions_card(card):
    """Five bars rested on a wrong count (5.48 / 3.78 / 4.27 / 3.86 / 2.90), and 2026 holds three payments."""
    response = await card(_Upstream(_TORONTO_DOMINION, _TORONTO_DOMINION_YEARS, 110.12, 1623.2))
    assert _yields(response, "dividend") == pytest.approx([5.23, 4.81, 4.37, 3.94, 2.77, 3.14, 2.86, 2.09], abs=0.011)
    assert _yields(response, "buyback") == pytest.approx(
        [11.89, 11.90, 11.08, 10.97, 10.21, 9.03, 9.10, 9.77], abs=0.011)
    info = response.dividend_info
    assert (info.dividend_per_share, info.dividend_per_share_year) == (pytest.approx(4.464, abs=0.001), "2025")
    assert [d.year for d in info.annual_dividends] == ["2021", "2022", "2023", "2024", "2025"]
    assert (info.dividend_growth_pct, info.dividend_growth_years) == (pytest.approx(46.1, abs=0.1), 4)


@pytest.mark.asyncio
async def test_the_closes_cost_no_request_of_their_own(card):
    """The ex-dividend dates read the same series: one request, as long as both ask for the same window. The
    spin-off check reads a shorter one."""
    upstream = _scotiabank()
    response = await card(upstream)
    assert sorted(day for endpoint, day in upstream.asked if endpoint == _FULL) == [_FROM, "2025-01-21"]
    assert response.dividend_info.ex_dividend_date == "2026-10-06"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [FMPUnavailableException("503"), [], {}, None, "junk", [{"date": "2026-10-31"}]])
async def test_without_the_closes_fmps_caps_stand(card, answer):
    upstream = _scotiabank()
    upstream.answers[_FULL, _FROM] = answer
    response = await card(upstream)                         # and the build is not degraded
    assert _yields(response, "dividend")[-3:] == pytest.approx([5.87, 5.22, 5.21], abs=0.011)


@pytest.mark.asyncio
async def test_the_closes_in_fmps_older_shape_are_read_too(card):
    upstream = _scotiabank()
    upstream.answers[_FULL, _FROM] = {"historical": upstream._rows(_FULL, {"from": _FROM})}
    assert _yields(await card(upstream), "dividend")[-3:] == pytest.approx([4.32, 3.86, 3.77], abs=0.011)


@pytest.mark.asyncio
async def test_todays_count_is_the_profiles_and_without_one_the_quotes(card):
    upstream = _scotiabank()
    upstream.profile["price"] /= 2                          # twice the shares: nothing can be judged
    assert _yields(await card(upstream), "dividend")[-1] == pytest.approx(5.21, abs=0.011)
    upstream.profile, upstream.quote["currency"] = {}, "USD"
    assert _yields(await card(upstream), "dividend")[-1] == pytest.approx(3.77, abs=0.011)


@pytest.mark.asyncio
async def test_a_payment_of_two_years_ago_is_not_the_last_ex_dividend_date(card):
    """The closes' window is longer than the one the date was always read from."""
    response = await card(_scotiabank(ex_dividend="2025-04-30"))
    assert response.dividend_info.ex_dividend_date is None


@pytest.mark.asyncio
async def test_a_first_year_of_dividends_left_out_still_makes_a_payer(card):
    """The bars ask whether the company pays at all, and the whole record answers."""
    quarters = [q if q[0] > "2025-10-31" else (*q[:5], 0, *q[6:]) for q in _TORONTO_DOMINION]
    years = [y if y[0] == "2026" else (*y[:3], 0, 0, 0) for y in _TORONTO_DOMINION_YEARS]
    response = await card(_Upstream(quarters, years, 110.12, 1623.2))
    assert _yields(response, "dividend")[-1] == pytest.approx(2.09, abs=0.011)
