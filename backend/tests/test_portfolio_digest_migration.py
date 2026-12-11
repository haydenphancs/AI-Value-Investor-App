"""Weekly AI portfolio digest — migration 219 (`portfolio_digest_cache`, `portfolio_digest_attempts`,
`claim_portfolio_digest_attempt`).

Source-scan over the SQL (comments stripped, so prose cannot satisfy an assertion): idempotent
DDL, service-role-only grants, a SECURITY DEFINER claim that serialises per account and has no
EXCEPTION block (an error must reach the backend, which fails closed), no FK on the ledger's
portfolio id, and parity between the SQL and the names the service uses.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services import portfolio_digest_service as svc

_MIGRATION = Path(__file__).resolve().parents[1] / "database/migrations/219_portfolio_digest.sql"
_FN_SIG = "public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer)"


def _sql() -> str:
    raw = _MIGRATION.read_text()
    raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    return "\n".join(line.split("--", 1)[0] for line in raw.splitlines())


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _table_body(name: str) -> str:
    m = re.search(rf"CREATE TABLE IF NOT EXISTS public\.{name} \((.*?)\n\);", _sql(), flags=re.S)
    assert m, f"{name} not created idempotently"
    return m.group(1)


def _function_body() -> str:
    m = re.search(r"AS \$\$(.*?)\$\$;", _sql(), flags=re.S)
    assert m
    return m.group(1)


def test_it_is_one_transaction_with_a_why_header():
    raw = _MIGRATION.read_text()
    assert raw.startswith("-- 219_portfolio_digest.sql")
    code = _norm(_sql())
    assert code.startswith("BEGIN;") and code.endswith("COMMIT;")


def test_every_create_is_idempotent():
    sql = _sql()
    for stmt in re.findall(r"CREATE (?:UNIQUE )?(TABLE|INDEX)\s+(\S+(?: \S+ \S+)?)", sql):
        assert "IF NOT EXISTS" in stmt[1], stmt
    assert "CREATE FUNCTION" not in sql and "CREATE OR REPLACE FUNCTION" in sql
    for policy in re.findall(r'CREATE POLICY "([^"]+)"', sql):
        assert f'DROP POLICY IF EXISTS "{policy}"' in sql, policy


@pytest.mark.parametrize("table", [svc.CACHE_TABLE, svc.ATTEMPTS_TABLE])
def test_each_table_is_service_role_only(table):
    sql = _norm(_sql())
    assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;" in sql
    assert f"REVOKE ALL ON public.{table} FROM anon, authenticated;" in sql
    assert f"GRANT ALL ON public.{table} TO service_role;" in sql
    assert f"GRANT USAGE, SELECT ON SEQUENCE public.{table}_id_seq TO service_role;" in sql
    assert re.search(rf"CREATE POLICY \"{table}_service_all\" ON public\.{table} FOR ALL TO "
                     r"service_role USING \(true\) WITH CHECK \(true\);", sql)
    assert not re.search(rf"ON public\.{table}[^;]*TO (?:anon|authenticated|public)\b", sql, re.I)


def test_the_claim_function_is_executable_by_the_service_role_only():
    sql = _norm(_sql())
    for role in ("PUBLIC", "anon", "authenticated"):
        assert f"REVOKE ALL ON FUNCTION {_FN_SIG} FROM {role};" in sql
    assert f"GRANT EXECUTE ON FUNCTION {_FN_SIG} TO service_role;" in sql
    assert len(re.findall(r"GRANT EXECUTE ON FUNCTION", sql)) == 1


def test_the_claim_is_definer_pinned_serialised_and_fails_loudly():
    sql = _norm(_sql())
    assert re.search(r"LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'public', 'pg_temp'", sql)
    body = _norm(_function_body())
    assert "pg_advisory_xact_lock(hashtextextended('portfolio_digest_attempt:' || p_user_id::text, 0))" in body
    assert "EXCEPTION WHEN" not in body.upper(), "an error must reach the backend (fail closed)"
    # The lock comes before the counts it protects.
    assert body.index("pg_advisory_xact_lock") < body.index("SELECT count(*)")
    # void attempts never count; both caps are read.
    assert body.count("outcome <> 'void'") == 2
    assert "v_user_used >= p_max_per_user OR v_portfolio_used >= p_max_per_portfolio" in body


def test_the_ledger_keeps_its_rows_when_a_portfolio_is_deleted():
    body = _table_body(svc.ATTEMPTS_TABLE)
    line = next(l for l in body.splitlines() if l.strip().startswith("portfolio_id"))
    assert "REFERENCES" not in line
    assert re.search(r"user_id\s+UUID NOT NULL REFERENCES public\.users\(id\) ON DELETE CASCADE", body)


def test_the_cache_cascades_with_the_portfolio_and_the_account():
    body = _table_body(svc.CACHE_TABLE)
    assert re.search(r"portfolio_id\s+UUID NOT NULL REFERENCES public\.portfolios\(id\) ON DELETE CASCADE", body)
    assert re.search(r"user_id\s+UUID NOT NULL REFERENCES public\.users\(id\) ON DELETE CASCADE", body)


def test_the_upsert_target_is_the_unique_key():
    body = _norm(_table_body(svc.CACHE_TABLE))
    cols = svc.CACHE_CONFLICT.replace(",", ", ")
    assert f"CONSTRAINT portfolio_digest_cache_key UNIQUE ({cols})" in body


def test_the_outcomes_match_the_service():
    body = _norm(_table_body(svc.ATTEMPTS_TABLE))
    m = re.search(r"CHECK \(outcome IN \(([^)]*)\)\)", body)
    assert m
    values = {v.strip().strip("'") for v in m.group(1).split(",")}
    assert values == {svc.OUTCOME_PENDING, svc.OUTCOME_READY, svc.OUTCOME_DEGRADED, svc.OUTCOME_VOID}
    assert "DEFAULT 'pending'" in body


def test_the_rpc_parameters_match_the_service_call():
    src = Path(svc.__file__).read_text()
    for param in ("p_user_id", "p_portfolio_id", "p_week_label", "p_max_per_portfolio", "p_max_per_user"):
        assert f'"{param}"' in src and param in _sql()
    assert f"FUNCTION public.{svc.CLAIM_RPC}(" in _sql()


def test_the_week_label_check_accepts_what_the_service_writes():
    from datetime import datetime

    from app.services.portfolio_digest_facts import covered_week
    from app.utils.market_hours import ET

    pattern = re.search(r"week_label ~ '([^']+)'", _sql()).group(1)
    for when in (datetime(2026, 12, 12, tzinfo=ET), datetime(2027, 1, 2, tzinfo=ET)):
        assert re.fullmatch(pattern.replace("\\d", "[0-9]"), covered_week(when).label)


def test_both_tables_are_curated_and_pinned_service_role_only():
    from scripts.schema_curation import CURATION  # noqa: PLC0415

    for table in (svc.CACHE_TABLE, svc.ATTEMPTS_TABLE):
        assert f"public.{table}" in CURATION
    grants = (Path(__file__).parent / "test_table_grants_service_role_only.py").read_text()
    assert '"219": ("portfolio_digest_cache", "portfolio_digest_attempts")' in grants
