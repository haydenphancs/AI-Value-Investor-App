"""Cay AI's benchmark line names the figures' basis (contract D1, 2026-12-21).

The Overview Performance numbers are PRICE changes (closes only, dividends not reinvested), and
the card now says "Average annual price change" with "Price change only. Excludes dividends."
The chat context line used to call the same figures "Average annual return", so the AI could
repeat a claim the card no longer makes. `_screen_benchmark` now follows `return_basis`:

* "price" with a `basis_note` (stocks, funds, indexes) → "... price change excluding dividends";
* "price" without one (a coin, a commodity: nothing to exclude) → "... price change";
* anything else, missing or malformed (an older server, a row persisted before D1) → the old
  "Average annual return", byte for byte.
"""
import pytest

from app.services import chat_context_resolver as ccr

_NOTE = "Price change only. Excludes dividends."


def _payload(**over):
    summary = {"avg_annual_return": 12.3, "sp_benchmark": 10.1, "benchmark_name": "S&P 500",
               "window_label": "5-year", "since_date": "Dec 21, 2021",
               "alltime_annual_return": 9.1, "alltime_benchmark": 8.4,
               "alltime_since_date": "Oct 5, 2006"}
    summary.update(over)
    return {"benchmark_summary": summary}


_OLD = ("Average annual return (5-year, since Dec 21, 2021): +12.30%; S&P 500 over the same "
        "window +10.10%. All-time (since Oct 5, 2006): +9.10% vs S&P 500 +8.40%")


def test_without_a_basis_the_line_is_exactly_as_before():
    assert ccr._screen_benchmark(_payload()) == _OLD


@pytest.mark.parametrize("basis", ["price", "PRICE", " Price \t"])
def test_a_price_basis_with_a_note_says_the_dividends_are_left_out(basis):
    line = ccr._screen_benchmark(_payload(return_basis=basis, basis_note=_NOTE))
    assert line == _OLD.replace("Average annual return",
                                "Average annual price change excluding dividends")
    assert "return" not in line.lower()


@pytest.mark.parametrize("note", [None, "", "   ", 7], ids=["none", "empty", "blank", "not-a-string"])
def test_a_price_basis_without_a_note_names_no_dividends(note):
    line = ccr._screen_benchmark(_payload(return_basis="price", basis_note=note))
    assert line == _OLD.replace("Average annual return", "Average annual price change")
    assert "dividend" not in line.lower() and "return" not in line.lower()


@pytest.mark.parametrize("basis", ["total", "", "prices", None, 5, ["price"], {"price": 1}],
                         ids=["total", "empty", "near-miss", "none", "int", "list", "dict"])
def test_any_other_basis_keeps_the_old_name(basis):
    assert ccr._screen_benchmark(_payload(return_basis=basis, basis_note=_NOTE)) == _OLD


def test_the_unavailable_benchmark_is_still_said_never_printed():
    line = ccr._screen_benchmark(_payload(return_basis="price", basis_note=_NOTE,
                                          benchmark_available=False, sp_benchmark=0.0))
    assert line.startswith("Average annual price change excluding dividends (5-year")
    assert "the S&P 500 comparison is not available" in line and "+0.00%" not in line


def test_no_figure_still_means_no_line():
    assert ccr._screen_benchmark(_payload(avg_annual_return=None, return_basis="price",
                                          basis_note=_NOTE)) is None
