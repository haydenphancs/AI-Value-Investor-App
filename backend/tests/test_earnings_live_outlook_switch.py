"""The Outlook table's switch, `EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED` (owner 2026-12-03: "Yes,
switch + replay", then, after the replay over 37 real releases, "Turn it on"): ON by default.

Off = the response's `outlook` is None (the app shows the company's one sentence, `guidance`, as
before), and no previous release is read: no SEC call and no model call for a prior. This
release's guide rows are still read and stored, and a prior is still queued, so turning the
switch on tags the reports read while it was off, with no restart.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

import app.services.earnings_filing_service as efs
import app.services.earnings_live_service as els
from app.config import Settings, settings
from app.schemas.tracking import EarningsLiveResponse

from test_earnings_live_outlook import (  # noqa: F401  (`watcher` is a fixture)
    _ALL, _EXPECTED_CRM, _PRIOR, AUG_ACC, CIK, REPORT, _Model, _SEC, _eps, _extras, _figures,
    _no_sleep, _payload_rows, _rev, _round, watcher,
)
from test_earnings_live_outlook_hardening import _LATER, _LATEST, _restored


def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", False)


def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", True)


def test_the_switch_is_on_by_default():
    assert Settings.model_fields["EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED"].default is True


@pytest.mark.parametrize("value, on", [(True, True), (False, False), (1, False), ("true", False),
                                       (None, False)])
def test_only_an_exact_true_turns_it_on(monkeypatch, value, on):
    monkeypatch.setattr(settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", value)
    assert efs.outlook_table_enabled() is on


def _snap(filing):
    return SimpleNamespace(
        eps=_eps(4.14), revenue=_rev(11.6e9), status=els.STATUS_REPORTED, preliminary=False,
        checked_at=None, filing=filing, poll_seconds=None, company_name="Salesforce, Inc.",
        live_label=False)


def _payload(filing):
    return els.live_payload("CRM", REPORT, _snap(filing), company_name=None, eps_estimate=None,
                            revenue_estimate=None, extras=_extras(), today=REPORT)


def test_off_the_response_has_no_table_and_keeps_the_sentence(monkeypatch):
    _off(monkeypatch)
    filing = _figures(_ALL, _PRIOR, prior_acc=AUG_ACC)
    filing = efs.FilingFigures(**{**filing.__dict__,
                                  "guidance": "Salesforce raises FY27 revenue guidance."})
    payload = _payload(filing)
    assert payload["outlook"] is None
    assert payload["guidance"] == "Salesforce raises FY27 revenue guidance."
    response = EarningsLiveResponse.model_validate(payload)
    assert response.outlook is None and response.guidance == payload["guidance"]
    assert payload["filing"] is not None, "the link stays"


def test_on_the_response_has_the_table(monkeypatch):
    _on(monkeypatch)
    assert _payload(_figures(_ALL, _PRIOR, prior_acc=AUG_ACC))["outlook"] == _EXPECTED_CRM


@pytest.mark.asyncio
async def test_off_a_round_reads_no_previous_release_but_keeps_this_ones_rows(monkeypatch,
                                                                               watcher):
    _off(monkeypatch)
    sec, model, delivered = _SEC(), _Model(), []
    found = await _round(watcher, sec, model, delivered)
    figures = found["CRM"]
    assert figures.revenue == 11.6e9 and len(figures.guidance_rows) == 6, "rows still read"
    assert model.tags == ["earnings_live_extract"], "no model call for a prior"
    assert not any(AUG_ACC in call for call in sec.calls), sec.calls
    assert delivered == []
    assert not watcher.has_prior_waiting(REPORT), "no round is run for a prior while off"


@pytest.mark.asyncio
async def test_turned_on_later_the_queued_prior_is_read_with_no_restart(monkeypatch, watcher):
    _off(monkeypatch)
    sec, model, delivered = _SEC(), _Model(), []
    await _round(watcher, sec, model, delivered)
    assert model.tags == ["earnings_live_extract"] and delivered == []

    _on(monkeypatch)
    assert watcher.has_prior_waiting(REPORT)
    await watcher.run_once(_LATER, [], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                           sleep=_no_sleep, on_prior=_collect(delivered))
    assert model.tags == ["earnings_live_extract", "earnings_live_extract_prior"]
    ((symbol, day, figures),) = delivered
    assert (symbol, day, figures.prior_accession) == ("CRM", REPORT, AUG_ACC)
    assert [r["change"] for r in _payload_rows(figures)] == ["new", "raised", "new", "raised"]


@pytest.mark.asyncio
async def test_off_a_restored_filing_waits_for_the_switch(monkeypatch, watcher):
    _off(monkeypatch)
    watcher.restore("CRM", REPORT, _restored())
    assert not watcher.has_prior_waiting(REPORT)
    sec, model, delivered = _SEC(), _Model(), []
    for at in (_LATER, _LATEST):
        await watcher.run_once(at, [], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                               sleep=_no_sleep, on_prior=_collect(delivered))
    assert sec.calls == [] and model.tags == [] and delivered == []

    _on(monkeypatch)
    for at in (_LATER, _LATEST):
        await watcher.run_once(at, [], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                               sleep=_no_sleep, on_prior=_collect(delivered))
    assert model.tags == ["earnings_live_extract_prior"]
    ((_, _, figures),) = delivered
    assert figures.prior_accession == AUG_ACC


@pytest.mark.asyncio
async def test_off_the_filing_tick_runs_no_round_for_a_prior_alone(monkeypatch):
    """`earnings_filing_tick` runs a round with nothing pending only for a prior; off, it runs
    none, so it never reaches SEC."""
    _off(monkeypatch)

    class _Watcher:
        def has_prior_waiting(self, day):  # what the real one answers while off
            return efs.outlook_table_enabled()

        async def run_once(self, *a: Any, **k: Any):  # pragma: no cover - must not run
            raise AssertionError("no round for a prior while the table is off")

    class _Service:
        async def restore_filings(self, now):
            return None

        def pending_symbols(self, day, watched):
            return []

        def late_filing_symbols(self, day, watched):
            return []

        def catch_up_filing_keys(self, today, watched):
            return []

    monkeypatch.setattr(els, "get_earnings_live_service", lambda: _Service())
    monkeypatch.setattr(efs, "get_earnings_filing_watcher", lambda: _Watcher())
    stats = await els.earnings_filing_tick(_LATER, watched=["CRM"])
    assert stats["filings"] == 0


def _collect(into: List[Any]):
    async def on_prior(symbol, day, figures):
        into.append((symbol, day, figures))
    return on_prior
