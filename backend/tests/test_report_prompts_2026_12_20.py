"""Report prompts and text guards, the 2026-12-20 deep check.

Every case here was served in a stored report (JOBY, ACHR, RKLB, ENPH, SNDK, INTC, MU ...) or is
the malformed twin of one. Pure functions only: no network, no model.
"""
import math

import pytest

from app.services.agents import narrative_prompts as np_
from app.services.agents.persona_config import get_persona_config
from tests.test_narrative_prompts import _fully_populated_report

P = get_persona_config("warren_buffett")
NAN, INF = float("nan"), float("inf")


# ── price move ──────────────────────────────────────────────────────

def _pa(**over):
    pa = {
        "change_pct": -28.1, "direction": "down", "window_label": "Since Nov 4",
        "tag": "Notable", "tier": "Notable", "z_score": 1.4, "sigma_daily_pct": 4.0,
        "prices": [10.0, 9.0, 8.0], "_news_headlines": [], "_news_scanned": True,
        "_window_start": "2026-11-04", "_last_bar": "2026-12-08", "_change_days": 24,
        "event": {"tag": "Earnings Beat", "date": "Nov 4"},
        "_earnings": {"date": "2026-11-04", "position": "inside_window", "reported": True,
                      "eps_result": "beat", "eps_surprise_pct": 11.5, "reaction_pct": 9.28},
    }
    pa.update(over)
    return pa


def _price_prompt(pa):
    return np_._price_action_narrative_prompt(P, "EV", {"price_action": pa})


def _headline_blocks(prompt):
    """(cause candidates, context) exactly as the prompt splits them."""
    body = prompt.split("RECENT MATCHED HEADLINES", 1)[1].split("EVIDENCE:")[0]
    head, _, tail = body.partition("OUTSIDE THE WINDOW (context")
    return head, tail


def test_a_report_the_shares_rose_on_is_never_the_cause_of_the_fall():
    pa = _pa()
    prompt = _price_prompt(pa)
    assert np_._pa_report_not_cause(pa) == "opposite"
    assert "Lead with them" not in prompt
    assert "never present the results as the cause" in prompt
    assert "so the results do not explain the fall" in prompt
    assert "EARNINGS does not explain the move" in prompt
    assert ".." not in prompt.split("WRITE 3 SENTENCES")[1].split("RULES:")[0]


@pytest.mark.parametrize("change,direction,ec,want", [
    (-28.1, "down", {"reaction_pct": 9.28}, "opposite"),
    (-20.6, "down", {"reaction_pct": -31.2}, None),
    (-28.1, "down", {"reaction_pct": 2.9}, None),                      # no real reaction
    (-28.1, "down", {"reaction_pct": -11.0, "move_since_pct": -26.0}, None),
    (-28.1, "down", {"reaction_pct": -4.0, "move_since_pct": -5.0}, "partial"),
    (-28.1, "down", {"reaction_pct": None, "move_since_pct": 6.0}, "opposite"),
    (-28.1, "down", {"reaction_pct": NAN, "move_since_pct": INF}, None),
    (-28.1, "down", {"reaction_pct": "x", "move_since_pct": True}, None),
    (0.01, "flat", {"reaction_pct": -9.0}, None),
    (None, "down", {"reaction_pct": 9.0}, None),
    (-28.1, "down", {"reaction_pct": 9.0, "reported": False}, None),
    (-28.1, "down", {"reaction_pct": 9.0, "position": "on_last_bar"}, None),
    (-28.1, "down", {}, None),
])
def test_when_a_report_explains_the_move(change, direction, ec, want):
    base = {"position": "inside_window", "reported": True}
    pa = _pa(change_pct=change, direction=direction, _earnings={**base, **ec})
    assert np_._pa_report_not_cause(pa) == want


@pytest.mark.parametrize("change,direction,start,ec,want", [
    # Opened on the report: up 4.2% that day, then down after the close. `move_since_pct`
    # nets the two, so it must not be read against the card's own move.
    (-7.2, "down", "2026-12-09", {"reaction_pct": -6.8, "move_since_pct": -3.3}, None),
    (-5.0, "down", "2026-12-09", {"reaction_pct": -3.5, "move_since_pct": 2.0}, None),
    (7.2, "up", "2026-12-09", {"reaction_pct": 6.8, "move_since_pct": 3.3}, None),
    (5.0, "up", "2026-12-09", {"reaction_pct": 3.5, "move_since_pct": -2.0}, None),
    # Opened on it, and the shares really went the other way across it (JOBY).
    (-28.1, "down", "2026-12-09", {"reaction_pct": 9.28, "move_since_pct": -20.0}, "opposite"),
    # A longer window: the report's own reaction is most of the move, part of it came back.
    (-12.0, "down", "2026-11-20", {"reaction_pct": -9.0, "move_since_pct": -5.0}, None),
    (-28.1, "down", "2026-11-20", {"reaction_pct": -4.0, "move_since_pct": -5.0}, "partial"),
    (-28.1, "down", "2026-11-20", {"reaction_pct": 1.0, "move_since_pct": 6.0}, "opposite"),
    # No readable window start: judged by the figures, as before.
    (-28.1, "down", None, {"reaction_pct": -4.0, "move_since_pct": -5.0}, "partial"),
    (-28.1, "down", "soon", {"reaction_pct": -4.0, "move_since_pct": -5.0}, "partial"),
])
def test_a_window_that_opens_on_the_report_is_not_judged_from_a_close_earlier(
        change, direction, start, ec, want):
    base = {"position": "inside_window", "reported": True, "date": "2026-12-09"}
    pa = _pa(change_pct=change, direction=direction, _window_start=start, _last_bar="2026-12-18",
             event={"tag": "Earnings Miss", "date": "Dec 9"}, _earnings={**base, **ec})
    assert np_._pa_report_not_cause(pa) == want
    prompt, digest = _price_prompt(pa), np_._digest_price_action({"price_action": pa})[0]
    assert ("Lead with them" in prompt) is (want is None)
    assert ("catalyst: Earnings Miss" in digest) is (want is None)
    assert ("the results" in np_.price_action_fact_text(pa)) is (want is not None)


@pytest.mark.parametrize("earnings", [None, {}, [], "x"])
def test_a_missing_or_malformed_report_never_breaks_the_price_prompt(earnings):
    prompt = _price_prompt(_pa(_earnings=earnings, event="bad", change_pct=None))
    assert "WRITE 3 SENTENCES" in prompt


def test_only_headlines_that_can_be_the_cause_are_offered_as_one():
    rows = [
        {"date": "2026-12-09", "tag": "M&A", "title": "After close"},
        {"date": "2026-11-01", "tag": "M&A", "title": "Before window"},
        {"date": "2026-12-07", "tag": "Regulatory", "title": "After the fall",
         "move_before_pct": -33.0, "move_since_pct": 4.0},
        {"date": "2026-11-20", "tag": "Guidance", "title": "Too late",
         "move_before_pct": -20.0, "move_since_pct": -8.0},
        {"date": "2026-11-10", "tag": "Regulatory", "title": "Probe opens",
         "move_before_pct": -2.0, "move_since_pct": -26.5},
        {"date": "2026-11-12", "tag": "Analyst", "title": "Old shape, no figures"},
    ]
    cause, context = _headline_blocks(_price_prompt(_pa(_news_headlines=rows)))
    assert "Probe opens" in cause and "Old shape, no figures" in cause
    for late in ("After close", "Before window", "After the fall", "Too late"):
        assert late in context and late not in cause
    assert "AFTER the chart's last close" in context and "before this window" in context
    assert "down 2.0% in the window before it, down 26.5% since" in cause


def _last_day_pa(**over):
    """Up 18.3% over the window, down 6% on its last day, on that day's headline."""
    pa = _pa(change_pct=18.3, direction="up", sigma_daily_pct=1.2, _earnings=None, event=None,
             _last_bar="2026-12-18", _last_session_pct=-6.0, _news_headlines=[
                 {"date": "2026-12-18", "tag": "Regulatory", "title": "Probe opens",
                  "move_before_pct": 25.8, "move_since_pct": -6.0},
                 {"date": "2026-12-16", "tag": "M&A", "title": "Late deal",
                  "move_before_pct": 24.0, "move_since_pct": -4.0}])
    pa.update(over)
    return pa


def test_the_last_sessions_own_headline_may_explain_that_session_only():
    prompt = _price_prompt(_last_day_pa())
    assert "LAST SESSION: down 6.0%" in prompt
    head, context = prompt.split("NEWS THAT CAME AFTER MOST OF THE MOVE", 1)
    context = context.split("EVIDENCE:")[0]
    causes, session = head.split("NEWS OF THE LAST SESSION (", 1)
    assert "Probe opens" in session and "Probe opens" not in causes + context
    assert "may explain the LAST SESSION only, not the window's move" in session
    assert "none that could have caused this move" in causes
    assert "Late deal" in context and "Late deal" not in causes + session
    assert "cause of that session only" in prompt


@pytest.mark.parametrize("over", [
    {"_last_session_pct": -0.5},   # an ordinary day: no LAST SESSION line asks for a cause
    {"_last_session_pct": None}, {"sigma_daily_pct": None},
])
def test_with_no_last_session_line_a_late_headline_is_plain_context(over):
    pa = _last_day_pa(**over)
    assert [np_._pa_headline_timing(h, pa) for h in pa["_news_headlines"]] == ["after_move"] * 2
    prompt = _price_prompt(pa)
    assert "NEWS OF THE LAST SESSION" not in prompt and "that session only" not in prompt


def test_a_report_headline_of_the_last_session_is_marked_the_same_way():
    ec = {"date": "2026-12-03", "position": "inside_window", "reported": True, "reaction_pct": 15.0,
          "headlines": [{"date": "2026-12-18", "title": "Probe wire"}]}
    rows = _last_day_pa()["_news_headlines"]
    prompt = _price_prompt(_last_day_pa(_earnings=ec, _news_headlines=rows))
    assert "[2026-12-18, may explain the LAST SESSION only, not the window's move] Probe wire" in prompt


def test_a_last_day_headline_that_made_the_move_stays_a_cause():
    rows = [{"date": "2026-12-18", "title": "Deal", "move_before_pct": 1.0, "move_since_pct": 17.0}]
    pa = _last_day_pa(_last_session_pct=17.0, _news_headlines=rows)
    assert np_._pa_headline_timing(rows[0], pa) is None


def test_when_no_headline_can_be_the_cause_the_prompt_says_so():
    rows = [{"date": "2026-12-12", "tag": "Regulatory", "title": "Probe"}]
    cause, context = _headline_blocks(_price_prompt(_pa(_news_headlines=rows)))
    assert "none that could have caused this move" in cause
    assert "Probe" in context


def test_a_report_headline_borrows_the_move_of_a_matched_one_of_the_same_day():
    ec = {"position": "inside_window", "reported": True, "reaction_pct": -9.0,
          "headlines": [{"date": "2026-12-07", "title": "Late wire"},
                        {"date": "2026-11-05", "title": "Early wire"}]}
    prompt = _price_prompt(_pa(_earnings=ec, _news_headlines=[
        {"date": "2026-12-07", "tag": "M&A", "title": "Same day", "move_since_pct": -1.0}]))
    assert "[2026-12-07, after most of the move] Late wire" in prompt
    assert "[2026-11-05] Early wire" in prompt


@pytest.mark.parametrize("match,expected", [
    (True, "Buyback: Micron Reports Thursday"),
    (None, "Buyback: Micron Reports Thursday"),          # an older collection has no key
    (False, "the article's text mentions Buyback"),
])
def test_a_body_only_match_is_not_presented_as_the_headline(match, expected):
    row = {"date": "2026-11-10", "tag": "Buyback", "title": "Micron Reports Thursday"}
    if match is not None:
        row["title_match"] = match
    prompt = _price_prompt(_pa(_news_headlines=[row]))
    assert expected in prompt
    assert ("Buyback: Micron" in prompt) is (match is not False)


def test_a_truncated_feed_never_reads_as_no_news():
    prompt = _price_prompt(_pa(_news_truncated=True, _news_oldest="2026-12-06"))
    assert "none in window" not in prompt
    assert "none found back to 2026-12-06" in prompt
    assert "Do not say there was no news in the window" in prompt
    # No readable date, and with headlines: still said.
    assert "none found in the newest articles" in _price_prompt(
        _pa(_news_truncated=True, _news_oldest=None))
    assert "Headlines were read only back to 2026-12-06" in _price_prompt(_pa(
        _news_truncated=True, _news_oldest="2026-12-06",
        _news_headlines=[{"date": "2026-12-07", "tag": "M&A", "title": "T"}]))
    assert "RECENT MATCHED HEADLINES: none in window" in _price_prompt(_pa())


@pytest.mark.parametrize("rows", [None, "x", [None, 3, {}, {"title": ""}], {"title": "x"}])
def test_malformed_headline_rows_are_skipped(rows):
    assert "RECENT MATCHED HEADLINES: none in window" in _price_prompt(_pa(_news_headlines=rows))


def test_the_chart_dates_are_stated_when_known():
    assert "from the 2026-11-04 close to the 2026-12-08 close" in _price_prompt(_pa())
    assert "Measured from" not in _price_prompt(_pa(_window_start=None))
    assert "Measured from" not in _price_prompt(_pa(_last_bar="soon"))


def test_the_last_session_is_never_read_off_hourly_prices():
    # Hourly closes: the last two points are one hour apart, not one session.
    hourly = {"prices": [100.0, 80.0], "_change_days": 10}
    assert np_._price_action_last_session_line(_pa(**hourly)) == ""
    assert "20.0%" in np_._price_action_last_session_line(_pa(prices=[100.0, 80.0]))
    told = np_._price_action_last_session_line(_pa(**hourly, _last_session_pct=-12.3))
    assert "12.3%" in told
    for missing in (None, NAN, "x"):
        assert np_._price_action_last_session_line(
            _pa(prices=[100.0, 80.0], _last_session_pct=missing)) == ""


@pytest.mark.parametrize("text,blamed", [
    ("Joby dropped 28.1%, driven by a quarterly report released inside the window.", True),
    ("The stock fell because the company reported weak quarterly results.", True),
    ("Quarterly results sent the shares lower.", True),
    ("The stock fell despite quarterly results that beat estimates.", False),
    ("The fall was not driven by the quarterly results.", False),
    ("No single cause is confirmed. The shares rose 9.3% because of the quarterly results.", False),
    ("The stock fell on a Commerce probe, after the quarterly results.", False),
    ("The stock fell, driven by a tariff ruling. Results came earlier.", False),
    ("", False),
    # Another cause that only mentions a "report", or denies the results after naming them.
    ("Joby fell 28.1% since Nov 4, triggered by a short seller report.", False),
    ("The drop was triggered by a Reuters report on an FAA delay.", False),
    ("The stock fell 28.1%, driven by a share sale announced on Dec 2, so the results do not explain it.", False),
    ("The fall was caused by dilution from a stock offering that outweighed the earnings beat.", False),
    ("No single cause of the 28.1% fall is confirmed, because the results themselves do not explain it.", False),
    ("The fall was driven by an FAA delay, and the results do not explain it.", False),
    ("The results beat estimates, and a downgrade sent the shares lower.", False),
    ("The fall was triggered by poor flight test results.", False),
    ("The report did not cause the drop.", False),
    ("Results drove a 9.3% gain, and the slide came later.", False),
    ("The shares fell later because results with strong sales sent them up 9.3%.", False),
    # The same false blame in other words.
    ("The main cause of the 28.1% drop is the quarterly report.", True),
    ("Joby fell 28.1%, driven by a quarterly report showing costs up 40%.", True),
    ("The stock fell because third quarter results showed cash burn rising.", True),
    ("The shares dropped 28.1% as investors punished its Nov 4 results.", True),
    ("The 28.1% drop stems from the Nov 4 earnings report.", True),
    ("The stock fell because a 2.5% miss marked the quarterly results.", True),
    ("The stock fell because the quarterly results did not impress.", True),
])
def test_the_guard_catches_only_text_that_blames_the_results(text, blamed):
    out = np_.guard_price_action_narrative(text, _pa())
    assert (out != text) is blamed
    if blamed:
        assert "the results do not explain the fall" in out
    # The same words on a report the shares FELL on are fine.
    fell = _pa(_earnings={**_pa()["_earnings"], "reaction_pct": -12.0})
    assert np_.guard_price_action_narrative(text, fell) == text


def test_the_digest_never_calls_the_report_the_catalyst_of_a_move_against_it():
    line = np_._digest_price_action({"price_action": _pa()})[0]
    assert "catalyst: Earnings" not in line and "not its cause" in line
    fell = _pa(_earnings={**_pa()["_earnings"], "reaction_pct": -12.0})
    assert "catalyst: Earnings Beat" in np_._digest_price_action({"price_action": fell})[0]
    other = _pa(event={"tag": "Regulatory", "date": "Nov 9"})
    assert "catalyst: Regulatory" in np_._digest_price_action({"price_action": other})[0]


# ── revenue engine ──────────────────────────────────────────────────

def _seg(name, curr, prior, total=100.0):
    return {"name": name, "current_revenue": curr, "previous_revenue": prior, "total_revenue": total}


def _engine_prompt(segs, **shell):
    engine = {"segments": segs, "total_revenue": 100.0, "revenue_unit": "B", **shell.pop("engine", {})}
    return np_._revenue_engine_analysis_note_prompt(P, "EV", {"revenue_engine": engine, **shell})


def _frame(prompt):
    return next(l for l in prompt.splitlines() if l.startswith("FRAME:"))


def test_a_small_measured_segment_is_not_the_engine():
    prompt = _engine_prompt([_seg("Edge", 60, 0), _seg("Datacenter", 26, 0), _seg("Consumer", 14, 10)])
    assert "Consumer is the engine" not in prompt
    assert "Edge carries 60% of revenue" in _frame(prompt)
    assert "Use the YoY numbers above" not in prompt


def test_placeholder_segments_are_never_the_lead():
    prompt = _engine_prompt([_seg("Other Segments", 80, 60), _seg("Cloud", 20, 10)])
    assert "Cloud is the engine" in _frame(prompt) and "Other Segments is" not in _frame(prompt)
    only = _frame(_engine_prompt([_seg("Reportable  Segment", 98, 88), _seg("other", 2, 1)]))
    assert "names no real business segment" in only and "Reportable" not in only


NO_MONEY = "Do not state any money amount (the card beside this line shows the figures in its own format)"


@pytest.mark.parametrize("segs,rule", [
    # Wafer, 90% of revenue, has no prior year: YoY is ruled out, so it is never asked for.
    ([_seg("Wafer", 90, 0), _seg("Mask", 10, 9)], "; cite the shares of revenue only."),
    ([_seg("Reportable Segment", 100, 50)], "."),
    ([_seg("Wafer", 90, 60), _seg("Mask", 10, 9)],
     "; cite the shares of revenue and the YoY changes only."),
])
def test_the_no_amounts_rule_never_asks_for_a_figure_the_frame_ruled_out(segs, rule):
    lines = _engine_prompt(segs, engine={"reporting_currency": "TWD"}).splitlines()
    assert [l for l in lines if l.startswith("Do not state any money")] == [NO_MONEY + rule]
    closing = lines[[l.startswith("Do not state any money") for l in lines].index(True) - 1]
    assert ("cite a YoY number" in closing) is ("YoY" not in rule)


def test_the_placeholder_names_match_the_collectors():
    from app.services.agents import ticker_report_data_collector as collector
    names = ["Other", "Unallocated", "other segments", "All Other", "Reportable Segment",
             "Operating  Segments", "Segment", "Other Products", "Segment Solutions", "Cloud"]
    for name in names:
        assert np_._is_placeholder_segment(name) == collector._is_placeholder_segment(name), name


@pytest.mark.parametrize("segs", [
    [None, "x", _seg("Cloud", NAN, INF)], [_seg("Cloud", "80", None)], [_seg("Cloud", -5, 3)],
    [_seg("Cloud", 0, 0, 0)], [], None,
])
def test_malformed_segments_never_crash_or_print_nan(segs):
    prompt = _engine_prompt(segs)
    assert "nan" not in _frame(prompt).lower() and "inf" not in _frame(prompt).lower().split()
    np_._digest_revenue_engine({"revenue_engine": {"segments": segs, "total_revenue": NAN}})


def test_older_segment_figures_name_their_own_year():
    segs = [_seg("Space", 70, 39), _seg("Launch", 30, 17)]
    timeline = {"annual_timeline": [{"period": "2025"}, {"period": "2026", "is_forecast": True}]}
    report = {"engine": {"period": "FY 2024"}, "revenue_forecast": timeline}
    assert "these segment figures are for FY2024, not FY2025" in _engine_prompt(segs, **report)
    digest = np_._digest_revenue_engine({
        "revenue_engine": {"segments": segs, "total_revenue": 100.0, "revenue_unit": "B",
                           "period": "FY 2024"},
        "revenue_forecast": timeline})[0]
    assert digest.endswith("(FY2024, not FY2025)")


@pytest.mark.parametrize("segs,growth", [
    ([("Space", 70, 39), ("Launch", 30, 17)], True),
    ([("Reportable Segment", 244, None)], False),              # PL, 2026-10-23
    ([("Wafer", 90, None), ("Mask", 10, 9)], False),
])
def test_the_year_note_never_asks_for_growth_the_prompt_forbids(segs, growth):
    prompt = _engine_prompt([_seg(*x) for x in segs], engine={"period": "FY 2024"},
                            revenue_forecast={"annual_timeline": [{"period": "2025"}]})
    assert ("when citing their growth" in prompt) is growth
    assert ("when citing them" in prompt) is not growth
    assert ("cite a YoY number" in prompt) is not growth


@pytest.mark.parametrize("period,timeline", [
    ("FY 2025", [{"period": "2025"}]), (None, [{"period": "2025"}]), ("FY 2024", None),
    ("FY 2024", [None, {"period": "n/a"}]), ("2023-2024", [{"period": "2025"}]),
    ("FY 2024", [{"period": "2026", "is_forecast": True}]), (2024, [{"period": "2025"}]),
])
def test_no_lag_is_claimed_without_two_readable_years(period, timeline):
    assert np_._engine_year_lag({"revenue_engine": {"period": period},
                                 "revenue_forecast": {"annual_timeline": timeline}}) is None


def test_a_digest_of_placeholder_segments_only_is_omitted():
    assert np_._digest_revenue_engine({"revenue_engine": {
        "segments": [_seg("Reportable Segment", 100, 90)], "total_revenue": 100.0}}) == []


# ── fundamentals periods ────────────────────────────────────────────

def test_trailing_figures_are_tagged_and_fiscal_ones_excepted():
    cards = [
        {"title": "Profitability", "star_rating": 2, "metrics": [
            {"label": "Net Margin", "value": "-20.09%", "current_value": -20.09},
            {"label": "Gross Margin", "value": "35%"}]},
        {"title": "Valuation", "star_rating": 3, "metrics": [
            {"label": "P/E", "value": "20", "current_value": 20.0},
            {"label": "P/FCF", "value": "31", "current_period": "FY2025"}]},
        {"title": "Health", "star_rating": 3, "metrics": [
            {"label": "Current Ratio", "value": "1.2"}, {"label": "Interest Coverage", "value": "4x"}]},
        {"title": "Growth", "star_rating": 3, "metrics": [{"label": "Revenue Growth", "value": "+1%"}]},
    ]
    line = np_._digest_fundamentals({"fundamental_metrics": cards})[0]
    assert "] (trailing twelve months; except Gross Margin last fiscal year)" in line
    assert "] (trailing twelve months; except P/FCF FY2025)" in line
    assert "] (latest balance sheet; except Interest Coverage trailing twelve months)" in line
    # A bank's card withholds that row, so the model never hears of it.
    cards[2]["metrics"].pop()
    bank = np_._digest_fundamentals({"fundamental_metrics": cards})[0]
    assert "] (latest balance sheet)" in bank and "nterest" not in bank
    assert line.rstrip().endswith("+1%]")


@pytest.mark.parametrize("metrics", [[], None, [None, "x"], [{"label": None, "value": None}]])
def test_a_card_with_no_readable_row_gets_no_period_and_no_crash(metrics):
    np_._digest_fundamentals({"fundamental_metrics": [
        {"title": "Profitability", "star_rating": 0, "metrics": metrics}]})


# ── forecast ────────────────────────────────────────────────────────

def _track(beat, met, missed, word="miss"):
    return [{"result": "beat"}] * beat + [{"result": "met"}] * met + [{"result": word}] * missed


@pytest.mark.parametrize("track,summary,want", [
    (_track(4, 1, 5), "Beat 4 of 10 · 1 met", "Beat 4 of 10 · 1 met · 5 missed"),
    (_track(4, 1, 5, "missed"), "Beat 4 of 10 · 1 met", "Beat 4 of 10 · 1 met · 5 missed"),
    (_track(9, 1, 0), "Beat 9 of 10 · 1 met", "Beat 9 of 10 · 1 met · 0 missed"),
    (_track(5, 0, 5), "Beat 5 of 10", "Beat 5 of 10"),
    (_track(4, 1, 4) + [{}], "Beat 4 of 10 · 1 met", "Beat 4 of 10 · 1 met"),
    (_track(4, 1, 4) + [None], "Beat 4 of 10 · 1 met", "Beat 4 of 10 · 1 met"),
    (None, "Beat 6 of 8", "Beat 6 of 8"),
    ([], None, None),
])
def test_a_met_quarter_is_not_counted_as_a_miss(track, summary, want):
    assert np_._beat_summary_text(
        {"beat_summary": summary, "earnings_track_record": track}) == want


def _forecast_prompt(yoys, **over):
    rows = [{"period": str(2023 + i), "revenue_yoy_pct": y, "is_forecast": False}
            for i, y in enumerate(yoys)]
    rows += [{"period": "2026", "revenue_yoy_pct": 160.0, "is_forecast": True},
             {"period": "2027", "revenue_yoy_pct": 120.0, "is_forecast": True}]
    rf = {"annual_timeline": rows, "cagr": 104.7, "projections": [], **over}
    return np_._revenue_forecast_insight_prompt(P, "EV", {"revenue_forecast": rf})


def test_growth_from_a_near_zero_base_is_never_compared_with_the_forecast():
    prompt = _forecast_prompt([39183.1])
    assert "39183" not in prompt and "39,183" not in prompt
    assert "near-zero revenue base" in prompt
    assert "not comparable (revenue grew from a near-zero base)" in prompt
    normal = _forecast_prompt([40.0, 200.0])
    assert "near-zero" not in normal


def _history(prompt):
    return next(l for l in prompt.splitlines() if l.startswith("HISTORICAL TREND"))


def test_a_year_left_out_of_the_history_is_said():
    # JOBY: only 2025 was dropped, so 2024's -87% read as the recent trend.
    joby = _forecast_prompt([-86.8, 39183.1])
    assert _history(joby).endswith("not comparable (revenue grew from a near-zero base)")
    assert "-87%" not in joby
    middle = _history(_forecast_prompt([40.0, 5000.0, 20.0]))
    assert middle.endswith("2023: +40%, 2024: not comparable (from a near-zero base), 2025: +20%")
    # An old near-zero year outside the three shown changes nothing.
    assert _history(_forecast_prompt([5000.0, 54.0, 15.0, 3.0])).endswith("YoY +54%, +15%, +3%")


@pytest.mark.parametrize("yoys", [[], [None], [NAN], ["x"], [1000.0], [-100.0]])
def test_odd_histories_keep_the_forecast_prompt_whole(yoys):
    prompt = _forecast_prompt(yoys)
    assert "near-zero" not in prompt and "nan" not in prompt.lower().split()


def test_malformed_timeline_rows_are_skipped():
    rf = {"annual_timeline": [None, "x", 3], "projections": []}
    np_._revenue_forecast_insight_prompt(P, "EV", {"revenue_forecast": rf})


# ── hidden signals ──────────────────────────────────────────────────

CONGRESS = {"num_buyers": 4, "num_sellers": 6, "net_direction": "balanced", "period": "12mo",
            "total_buys_in_millions": 4.17, "total_sells_in_millions": 0.12}
SHORT = {"percent_of_float": 19.5, "days_to_cover": 5.8, "change_3m": 33.0}


def _hidden(congress=None, short=None, **over):
    return {"hidden_market_signals": {"congress": congress, "short_interest": short, **over}}


def test_the_short_interest_change_says_what_changed():
    line = np_._digest_hidden_signals(_hidden(short=SHORT))[0]
    assert "shares sold short up 33% vs 3mo" in line
    assert ", up 33%" not in line


@pytest.mark.parametrize("change,want", [
    (0.4, "shares sold short flat vs 3mo"), (-8.0, "shares sold short down 8% vs 3mo"),
    (869.0, "shares sold short up 869% vs 3mo"),
])
def test_short_interest_change_words(change, want):
    assert want in np_._short_selling_digest(_hidden(short={**SHORT, "change_3m": change})[
        "hidden_market_signals"])


@pytest.mark.parametrize("change", [None, NAN, INF, "up", True])
def test_no_readable_change_means_no_trend(change):
    line = np_._digest_hidden_signals(_hidden(short={**SHORT, "change_3m": change}))[0]
    assert "vs 3mo" not in line and "19.5% of float" in line


@pytest.mark.parametrize("short", [{}, "x", {"percent_of_float": NAN, "days_to_cover": None}])
def test_short_data_without_a_figure_is_absent(short):
    assert np_._short_selling_digest({"short_interest": short}) is None


def test_the_congress_dollars_ride_beside_the_head_counts():
    line = np_._digest_hidden_signals(_hidden(congress=CONGRESS))[0]
    assert "Congress 4 buyers / 6 sellers ($4.2M bought, $120K sold), net balanced (12mo)" in line


@pytest.mark.parametrize("buys,sells", [(None, 1.0), (NAN, 1.0), (0, 0), (-1.0, 2.0), ("x", 2.0)])
def test_unreadable_congress_dollars_are_left_out(buys, sells):
    row = {**CONGRESS, "total_buys_in_millions": buys, "total_sells_in_millions": sells}
    assert "$" not in np_._digest_hidden_signals(_hidden(congress=row))[0]


@pytest.mark.parametrize("value,want", [
    (0, "$0"), (0.0001, "$1K"), (0.04, "$40K"), (0.9994, "$999K"), (0.9996, "$1.0M"),
    (99.96, "$100M"), (999.6, "$1.0B"), (None, None), (NAN, None), (-1, None), (True, None),
])
def test_disclosure_totals_never_print_zero_millions(value, want):
    assert np_._about_usd_millions(value) == want


def test_a_failed_congress_feed_is_said_not_silent():
    gone = np_._digest_hidden_signals(_hidden(short=SHORT, congress_unavailable=True))[0]
    assert "Congress data unavailable, do not comment on it" in gone
    half = np_._digest_hidden_signals(_hidden(congress=CONGRESS, congress_unavailable=True))[0]
    assert "partial data" in half and "unavailable" not in half
    assert np_._digest_hidden_signals(_hidden(short=SHORT)) [0].count("Congress") == 0


def _hidden_prompt(**kw):
    return np_._hidden_market_signals_insight_prompt(P, "EV", _hidden(**kw))


def test_a_one_signal_card_asks_about_that_signal_only():
    short_only = _hidden_prompt(short=SHORT)
    assert "TOGETHER" not in short_only and "* CONGRESS" not in short_only
    assert "Write only about short selling" in short_only
    congress_only = _hidden_prompt(congress=CONGRESS)
    assert "* SHORT SELLING" not in congress_only and "squeeze" not in congress_only
    both = _hidden_prompt(short=SHORT, congress=CONGRESS)
    assert "TOGETHER" in both and "* CONGRESS" in both and "* SHORT SELLING" in both


@pytest.mark.parametrize("over", [{}, {"congress_unavailable": True}])
def test_an_empty_card_is_never_called_unremarkable(over):
    prompt = _hidden_prompt(short={}, congress=None, **over)
    assert "has no congressional trading or short selling figure" in prompt
    assert "looks unremarkable" not in prompt and "TOGETHER" not in prompt


def test_the_hidden_prompt_keeps_the_stock_price_out_of_it():
    prompt = _hidden_prompt(short=SHORT, congress=CONGRESS)
    assert "never the share price and never trading volume" in prompt
    assert "net direction EXACTLY as given" in prompt
    assert "never state or imply one" in prompt


# ── key management ──────────────────────────────────────────────────

def _km_prompt(holders, insiders=(), **shell):
    return np_._key_management_insight_prompt(P, "EV", {
        "key_management": {"top_holders": list(holders), "managers": list(insiders)}, **shell})


def _anchor(holders):
    return next(l for l in _km_prompt(holders).splitlines() if "DOMINANT HOLDER" in l)


def _holder(name, pct, value="$1B"):
    return {"name": name, "percent_ownership": pct, "ownership_value": value}


@pytest.mark.parametrize("pct,dominant", [(0.5, False), (4.94, False), (4.96, True), (5.0, True)])
def test_dominant_means_five_percent_as_printed(pct, dominant):
    line = _anchor([_holder("T", pct)])
    assert ("T holds" in line) is dominant
    assert ("none holds 5%+" in line) is not dominant


def test_a_holder_with_no_percent_is_never_dominant():
    for pct in (None, NAN, "n/a", -3.0):
        line = _anchor([_holder("T", pct)])
        assert "not established" in line and "T holds ($1B)" in line
        assert "nan%" not in line and "%" not in line
    assert "T holds 12.0%" in _anchor([_holder("U", None), _holder("T", 12.0)])
    assert "none holds 5%+" in _anchor([])


def _capital(known):
    ca = {"buyback_status": "none", "dividend_yield": 0.0, "buyback_yield": 0.0,
          "share_count_change_known": True, "share_count_change_pct": 1.0}
    if known is not None:
        ca["yields_known"] = known
    return {"insider_data": {"sentiment": "neutral", "transactions": [], "capital_allocation": ca}}


def test_unmeasured_yields_are_never_no_dividend_or_no_buybacks():
    prompt = _km_prompt([], **_capital(False))
    assert "pays no dividend" not in prompt and "could not be measured" in prompt
    digest = "\n".join(np_._digest_insider(_capital(False)))
    assert "buybacks" not in digest and "div yield" not in digest
    for known in (None, True):
        assert "pays no dividend" in _km_prompt([], **_capital(known))
        assert "buybacks none" in "\n".join(np_._digest_insider(_capital(known)))


# ── moat ────────────────────────────────────────────────────────────

def _moat(**over):
    return {"moat_competition": {"competitors": [
        {"name": "Delta", "ticker": "DAL", "threat_level": "high", "competitive_score": 9.0}],
        **over}}


def test_a_threat_score_is_never_called_a_bare_score():
    line = np_._competitor_prompt_line(_moat()["moat_competition"]["competitors"][0])
    assert "threat score 9.0/10" in line and ", score" not in line
    prompt = np_._moat_durability_note_prompt(P, "EV", _fully_populated_report())
    assert "never a moat pillar score" in prompt
    assert "No moat pillar was measured for any named competitor" in prompt


def test_the_competitive_line_carries_the_measured_structure():
    md = {"concentration": "oligopoly", "concentration_basis": None, "industry": "Solar"}
    prompt = np_._moat_competitive_insight_prompt(P, "EV", _moat(market_dynamics=md))
    assert "MEASURED STRUCTURE of the Solar industry: oligopoly" in prompt
    assert "two-horse race" not in prompt and "winner-take-most" not in prompt


@pytest.mark.parametrize("md", [None, {}, "x", {"concentration": "unknown"},
                                {"concentration": 3, "concentration_basis": ["x"]}])
def test_an_unmeasured_structure_is_never_named(md):
    assert np_._measured_structure_line({"market_dynamics": md}) == (
        "MARKET STRUCTURE: not measured. Name none.")


# ── macro ───────────────────────────────────────────────────────────

def _macro_job(report):
    return [j for j in np_.build_narrative_jobs(P, "EV", report) if "macro" in j.label.lower()]


def test_an_unmeasured_macro_tier_writes_no_brief_and_leaks_no_key():
    report = _fully_populated_report()
    assert len(_macro_job(report)) == 1
    before = len(np_.build_narrative_jobs(P, "EV", report))
    report["macro_data"].update(_unmeasured=True, risk_factors=[], overall_threat_level="low")
    jobs = np_.build_narrative_jobs(P, "EV", report)
    assert len(jobs) == before - 1
    assert "_unmeasured" not in report["macro_data"]
    report["macro_data"]["_unmeasured"] = False
    assert len(_macro_job(report)) == 1 and "_unmeasured" not in report["macro_data"]


def test_a_low_macro_level_with_no_factor_is_not_an_all_clear():
    block = np_._format_macro_watch_block(
        {"macro_data": {"overall_threat_level": "low", "risk_factors": []}})
    assert "No active macro risk factor" in block and "Never state" in block


# ── post-processing ─────────────────────────────────────────────────

@pytest.mark.parametrize("raw,want", [
    ("Net margin: -20.09% is weak.", "Net margin: -20.09% is weak."),
    ("Free cash flow: -$4.9B last year.", "Free cash flow: -$4.9B last year."),
    ("-$4.9B of free cash flow left.", "-$4.9B of free cash flow left."),
    ("-20.09% is the net margin.", "-20.09% is the net margin."),
    ("-TWD 394M went out.", "-TWD 394M went out."),
    ("- Margins fell.", "Margins fell."), ("* **Margins** fell.", "Margins fell."),
    ("-Margins fell.", "Margins fell."), ("• Margins fell.", "Margins fell."),
    ("Insight: margins fell.", "margins fell."), ("Bull Case: 38% growth.", "38% growth."),
    ("Summary: 38% growth.", "38% growth."), ("The takeaway: growth.", "growth."),
    ("Here is the narrative: Growth held.", "Growth held."),
    ("**Bull case:** Margins rose.", "Margins rose."), ("**Margins** fell.", "Margins fell."),
    ("Net margin –20.09% is weak.", "Net margin -20.09% is weak."),
    # The card's own title before a figure is a title, not a metric.
    ("Wall Street Insight: 24 analysts rate it a buy.", "24 analysts rate it a buy."),
    ("Price Action: 28% drop since Nov 4.", "28% drop since Nov 4."),
    ("**Revenue Engine:** 70% of sales ride on iPhone.", "70% of sales ride on iPhone."),
    ("Fundamentals & Growth: 38% margins lead.", "38% margins lead."),
    ("Key Management Insight: 5.7% holder.", "5.7% holder."),
    ("Moat & Competition: 3 rivals share it.", "3 rivals share it."),
    ("Operating margin: 38% leads.", "Operating margin: 38% leads."),
    # No letter and no digit is no answer.
    ("-", ""), ("- ", ""), ("…", ""), ("--", ""), ("—", ""), ("**", ""), (" _ ", ""),
    ("7", "7"), ("é", "é"),
])
def test_a_label_or_a_minus_before_a_figure_survives(raw, want):
    assert np_._post_process(raw) == want


def test_a_thesis_point_keeps_the_name_of_its_metric():
    points = np_._clean_thesis_points(["Free Cash Flow: trails net income.", "Bull case: Margins rose 4%."])
    assert points[0] == "Free Cash Flow: trails net income."
    assert points[1] == "Margins rose 4%."
    # With no header above it, the section's name is the only word on what fell.
    assert np_._clean_thesis_points(["Price Action: 28% drop since Nov 4."]) == [
        "Price Action: 28% drop since Nov 4."]


@pytest.mark.parametrize("watch,kept", [("-", None), ("…", None), ("Q4 debt", "Q4 debt")])
def test_a_lone_dash_is_never_a_factors_watch_line(watch, kept):
    factor = {"title": "Debt", "description": "Debt is 4.21x equity.", "severity": "high"}
    assert np_._clean_critical_factors([{**factor, "watch": watch}])[0].get("watch") == kept


@pytest.mark.parametrize("raw,want", [
    ("Revenue hit 43100000000 dollars.", "Revenue hit $43.1B."),
    ("Revenue hit $43,100,000,000 in 2026.", "Revenue hit $43.1B in 2026."),
    ("Insiders sold 5100000 shares.", "Insiders sold 5.1M shares."),
    ("Insiders sold 5,100,000 net shares.", "Insiders sold 5.1M net shares."),
    ("It was $999960000.", "It was $1.0B."), ("It was $1500000000000.", "It was $1.50T."),
])
def test_a_long_raw_amount_is_shortened(raw, want):
    assert np_._post_process(raw) == want


@pytest.mark.parametrize("raw", [
    "CIK 0001234567 filed.", "NAICS 3344131 covers chips.", "Revenue was $43.1B.",
    "It sold 250,000 shares.", "Assets were TWD 43100000000.", "About CAD 43100000000 dollars.", "Priced at $1234567.89.",
    "About $1,234,567 million.", "In 2026, 12 funds bought.",
])
def test_other_long_numbers_are_left_alone(raw):
    assert np_._post_process(raw) == raw


# ── the 2,200-character verdicts block ──────────────────────────────

def test_every_module_still_fits_the_verdicts_block_at_its_longest():
    r = _fully_populated_report()
    hms = r["hidden_market_signals"]
    hms["congress"].update(total_buys_in_millions=17.66, total_sells_in_millions=0.19,
                           num_buyers=14, num_sellers=12, net_direction="balanced")
    hms["congress_unavailable"] = True
    r["revenue_engine"]["period"] = "FY 2024"
    r["revenue_forecast"].update(annual_timeline=[{"period": "2025"}],
                                 beat_summary="Beat 4 of 10 · 1 met",
                                 earnings_track_record=_track(4, 1, 5))
    r["price_action"]["_earnings"] = {"date": "2026-10-29", "position": "inside_window",
                                      "reported": True, "reaction_pct": 9.3}
    prompt = np_._executive_summary_text_prompt(P, "EV", r)
    for start in ("REVENUE ENGINE", "MACRO threat", "WALL STREET", "HIDDEN SIGNALS"):
        assert start in prompt, start
    used = sum(len(l) + 1 for l in np_.build_module_digest(r).splitlines()
               if not l.upper().startswith("FUNDAMENTALS"))
    assert used <= np_._VERDICTS_CHAR_CAP
