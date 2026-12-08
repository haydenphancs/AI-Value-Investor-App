"""The one-off stored-report scrub (scripts/scrub_report_self_intro.py, 2026-12-07).

Hermetic: a fake Supabase client stands in; nothing leaves the process."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND / "scripts"))

import scrub_report_self_intro as scrub_mod  # noqa: E402

INTRO = "Yes, I'm Cay AI, an AI system by Caydex. Rocket Lab lands in the fast grower category."


def _report():
    return {
        "revenue_forecast": {"insight": INTRO, "values": [1, 2.5, None]},
        "overall_assessment": {"text": "Margins are 12%. Caydex shows the trend."},
        "critical_factors": [{"description": "I'm Cay AI."}, {"description": "Debt is low."}],
        "number": 3,
    }


def test_scrub_changes_only_the_opening_intro_and_keeps_intro_only_text():
    original = _report()
    new, changes, intro_only = scrub_mod.scrub(original, "ticker_report_data")
    assert new["revenue_forecast"]["insight"] == "Rocket Lab lands in the fast grower category."
    assert new["overall_assessment"] == original["overall_assessment"]
    assert new["critical_factors"][0]["description"] == "I'm Cay AI."  # never blanked
    assert intro_only == ["ticker_report_data.critical_factors[0].description"]
    assert [c[0] for c in changes] == ["ticker_report_data.revenue_forecast.insight"]
    assert new["revenue_forecast"]["values"] == [1, 2.5, None] and new["number"] == 3
    assert original["revenue_forecast"]["insight"] == INTRO  # input not mutated


@pytest.mark.parametrize("value", [None, "", 7, [], {}])
def test_scrub_tolerates_empty_and_odd_values(value):
    new, changes, intro_only = scrub_mod.scrub(value)
    assert new == value and not changes and not intro_only


class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.patch, self.rng = db, table, [], None, None

    def select(self, _cols):
        return self

    def eq(self, k, v):
        self.filters.append((k, v))
        return self

    def is_(self, k, v):
        self.filters.append((k, None))
        return self

    def order(self, _k):
        return self

    def range(self, a, b):
        self.rng = (a, b)
        return self

    def update(self, patch):
        self.patch = patch
        return self

    def execute(self):
        rows = [r for r in self.db[self.table] if all(r.get(k) == v for k, v in self.filters)]
        if self.patch is None:
            a, b = self.rng
            return type("R", (), {"data": rows[a:b + 1]})()
        self.db["writes"].append((self.table, dict(self.filters), self.patch))
        for r in rows:
            r.update(self.patch)
        return type("R", (), {"data": rows})()


class _FakeSb:
    def __init__(self, db):
        self.db = db

    def table(self, name):
        return _Q(self.db, name)


def _db():
    return {
        "writes": [],
        "research_reports": [
            {"id": "r1", "status": "completed", "ticker": "RKLB", "investor_persona": "peter_lynch",
             "completed_at": "2026-12-01T00:00:00+00:00", "executive_summary": "Plain summary.",
             "ticker_report_data": _report(), "pdf_path": "p.pdf"},
            {"id": "r2", "status": "completed", "ticker": "AAPL", "investor_persona": "warren_buffett",
             "completed_at": "2026-12-01T00:00:00+00:00", "executive_summary": None,
             "ticker_report_data": {"x": "Clean text."}, "pdf_path": None},
        ],
        "ticker_report_cache": [
            {"ticker": "RKLB", "persona": "peter_lynch", "cached_at": "2026-12-06T00:00:00+00:00",
             "ticker_report_data": _report()},
        ],
    }


def test_dry_run_writes_nothing(monkeypatch):
    db = _db()
    monkeypatch.setattr("app.database.get_supabase", lambda: _FakeSb(db))
    assert scrub_mod.run(apply=False) == 0
    assert db["writes"] == []
    assert db["research_reports"][0]["ticker_report_data"]["revenue_forecast"]["insight"] == INTRO


def test_apply_writes_only_changed_rows_fenced(monkeypatch):
    db = _db()
    monkeypatch.setattr("app.database.get_supabase", lambda: _FakeSb(db))
    assert scrub_mod.run(apply=True) == 0
    tables = [(w[0], w[1]) for w in db["writes"]]
    assert tables == [
        ("research_reports", {"id": "r1", "completed_at": "2026-12-01T00:00:00+00:00"}),
        ("ticker_report_cache", {"ticker": "RKLB", "persona": "peter_lynch",
                                 "cached_at": "2026-12-06T00:00:00+00:00"}),
    ]
    assert set(db["writes"][0][2]) == {"ticker_report_data"}  # summary was clean: untouched
    fixed = db["ticker_report_cache"][0]["ticker_report_data"]["revenue_forecast"]["insight"]
    assert fixed.startswith("Rocket Lab")
