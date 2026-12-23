"""Backend↔iOS contract for the credit history statement, plus the paging contract.

`CreditHistoryResponse` is decoded by `CreditTransactionDTO` / `CreditHistoryDTO` in
`frontend/ios/ios/Models/CreditHistoryModels.swift`. Swift's JSONDecoder is strict, so a
renamed or newly-non-optional field here is a decode CRASH on a money screen — not a
missing row. These tests pin the shape before the app does.

The paging half is here rather than in a separate file because the cursor IS part of the
wire contract: a stalled or repeating cursor makes the client re-request forever.

No Supabase, no network — the client is faked.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest

from app.schemas.credit_history import (
    CreditHistoryResponse,
    CreditTransactionResponse,
)
from app.services import credit_history_service
from app.services.credit_history_service import (
    DEFAULT_PAGE,
    MAX_PAGE,
    CreditHistoryService,
    CreditHistoryUnavailable,
    describe_transaction,
)

# Keys the iOS decoder reads. A rename on either side breaks the screen.
_ITEM_KEYS = {
    "id", "created_at", "delta", "kind", "title", "subtitle",
    "pool_note", "is_reversed", "reason",
}
_ENVELOPE_KEYS = {"items", "next_cursor"}


# ── fake Supabase ────────────────────────────────────────────────────────────

# A plain column name: the only `select()` entry the fake can honour.
_PLAIN_COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _selected_columns(args):
    """`select()`'s arguments → the column list, or None for every column.

    As `postgrest-py` builds it: the arguments joined with commas, whitespace dropped, and no
    argument at all is `*`. An alias, a cast, a JSON path or an embedded resource is refused
    with `pytest.fail` — a BaseException, so the service's `except Exception` cannot swallow it
    into a quietly empty answer.
    """
    columns = [c for c in "".join(",".join(args).split()).split(",") if c]
    if not columns or columns == ["*"]:
        return None
    unsupported = [c for c in columns if not _PLAIN_COLUMN.fullmatch(c)]
    if unsupported:
        pytest.fail(f"the fake cannot honour select{args!r}: {unsupported} — teach it first")
    return columns


class _FakeQuery:
    """Order-INDEPENDENT, because PostgREST is.

    `postgrest-py` serializes every filter and the limit into one query string, so the
    order the builder methods are called in does not affect the result — Postgres applies
    WHERE before LIMIT regardless. An eager `limit()` in this fake would truncate before a
    later `.lt()` filter ran and report a paging bug that cannot happen in production.
    So the limit is deferred to `execute()`, like the real thing.

    And it answers ONLY the columns `select()` named, like the real thing. Filters and the order
    still run on whole rows (Postgres evaluates WHERE / ORDER BY on columns the select list leaves
    out); `execute()` then drops every other column, and a named column a row lacks reads None
    (a NULL). Returning whole rows let the reversal probe stop selecting `delta` / `covered` with
    every test green, while the real statement then flagged no refund at all (2026-12-21 review).
    """

    def __init__(self, rows, log):
        self._rows = rows
        self._log = log
        self._limit = None
        self._columns = None  # None = every column

    def select(self, *a, **k):
        self._log.append(("select", a))
        self._columns = _selected_columns(a)
        return self

    def eq(self, col, val):
        self._log.append(("eq", col, val))
        self._rows = [r for r in self._rows if str(r.get(col)) == str(val)]
        return self

    def in_(self, col, vals):
        self._log.append(("in_", col, list(vals)))
        wanted = {str(v) for v in vals}
        self._rows = [r for r in self._rows if str(r.get(col)) in wanted]
        return self

    def lt(self, col, val):
        self._log.append(("lt", col, val))
        self._rows = [r for r in self._rows if int(r.get(col)) < int(val)]
        return self

    def order(self, col, desc=False):
        self._log.append(("order", col, desc))
        self._rows = sorted(self._rows, key=lambda r: r.get(col) or 0, reverse=desc)
        return self

    def limit(self, n):
        self._log.append(("limit", n))
        self._limit = n
        return self

    def execute(self):
        rows = self._rows if self._limit is None else self._rows[: self._limit]
        if self._columns is not None:
            rows = [{c: r.get(c) for c in self._columns} for r in rows]
        return type("R", (), {"data": list(rows)})()


class _FakeSupabase:
    def __init__(self, tables, fail_on=()):
        self.tables = tables
        self.fail_on = set(fail_on)
        self.log = []

    def table(self, name):
        self.log.append(("table", name))
        if name in self.fail_on:
            raise RuntimeError(f"simulated outage reading {name}")
        return _FakeQuery(list(self.tables.get(name, [])), self.log)


def _service(tables, fail_on=()):
    svc = CreditHistoryService.__new__(CreditHistoryService)  # skip get_supabase()
    svc.supabase = _FakeSupabase(tables, fail_on=fail_on)
    return svc


def _ledger_row(row_id, **over):
    row = {
        "id": row_id,
        "user_id": "u1",
        "delta": -1,
        "reason": "chat_charge",
        "ref_id": f"sess-{row_id}:abcd",
        "created_at": datetime(2026, 8, 22, 12, 0, tzinfo=timezone.utc),
        "granted_delta": -1,
        "purchased_delta": 0,
    }
    row.update(over)
    return row


# ── shape ────────────────────────────────────────────────────────────────────


def test_worst_case_row_still_validates_as_the_response_model():
    """Every nullable column NULL, an unknown split, an unmapped reason, no timestamp."""
    described = describe_transaction(
        {
            "id": 1,
            "delta": -20,
            "reason": None,
            "ref_id": None,
            "created_at": None,
            "granted_delta": None,
            "purchased_delta": None,
        }
    )
    payload = CreditHistoryResponse(items=[described], next_cursor=None).model_dump()
    revalidated = CreditHistoryResponse.model_validate(payload)
    assert len(revalidated.items) == 1


def test_item_keys_are_exactly_what_ios_decodes():
    keys = set(CreditTransactionResponse(id="1").model_dump().keys())
    assert keys == _ITEM_KEYS, (
        "iOS CreditTransactionDTO decodes these keys; a rename here is a decode crash"
    )


def test_envelope_keys_are_exactly_what_ios_decodes():
    assert set(CreditHistoryResponse().model_dump().keys()) == _ENVELOPE_KEYS


def test_non_optional_fields_survive_an_empty_construction():
    """`id` is the only required field; everything else must default so an older iOS
    build keeps decoding when a new column is added server-side."""
    item = CreditTransactionResponse(id="1")
    assert item.delta == 0 and item.kind == "other" and item.is_reversed is False
    assert item.subtitle is None and item.pool_note is None


def test_empty_response_is_a_valid_page_not_a_null():
    empty = CreditHistoryResponse()
    assert empty.items == [] and empty.next_cursor is None


def test_timestamps_cross_the_wire_as_strings_never_datetime():
    described = describe_transaction(_ledger_row(1))
    assert isinstance(described.created_at, str)
    assert not isinstance(described.created_at, datetime)


def test_id_and_cursor_are_strings_so_bigint_width_never_matters():
    described = describe_transaction(_ledger_row(9223372036854775807))
    assert isinstance(described.id, str)
    svc = _service({"credit_transactions": [_ledger_row(i) for i in range(1, 6)]})
    page = svc.list_for_user("u1", limit=2)
    assert isinstance(page.next_cursor, str)


def test_an_unknown_kind_a_null_subtitle_and_extra_keys_still_validate():
    """A newer backend's row read by this schema (or a hand-built payload): a kind nobody maps
    yet, every optional field null, and keys this build does not know must still validate —
    the server owns `kind`, and an older app draws an unknown one with its neutral glyph."""
    payload = {
        "items": [{
            "id": "7", "created_at": None, "delta": -3, "kind": "brand_new_kind",
            "title": "Something new", "subtitle": None, "pool_note": None,
            "is_reversed": False, "reason": "brand_new_reason",
            "a_field_from_the_future": {"nested": [1, 2]},
        }],
        "next_cursor": None,
        "page_meta_from_the_future": 1,
    }
    page = CreditHistoryResponse.model_validate(payload)
    item = page.items[0]
    assert (item.kind, item.subtitle, item.pool_note) == ("brand_new_kind", None, None)
    assert set(item.model_dump()) == _ITEM_KEYS, "an unknown key must be dropped, not echoed"
    assert set(page.model_dump()) == _ENVELOPE_KEYS


def test_field_types_match_what_the_strict_ios_decoder_reads():
    """`CreditTransactionDTO` decodes `subtitle` / `pool_note` / `created_at` with
    `decodeIfPresent(String.self, …)` and no `try?`: ONE row carrying a number there fails the
    WHOLE page. So the wire types are pinned here, not just the key names."""
    from typing import List, Optional

    item = CreditTransactionResponse.model_fields
    expected = {
        "id": str, "created_at": Optional[str], "delta": int, "kind": str, "title": str,
        "subtitle": Optional[str], "pool_note": Optional[str], "is_reversed": bool,
        "reason": str,
    }
    assert {name: f.annotation for name, f in item.items()} == expected
    assert item["id"].is_required(), "`id` is the one field iOS decodes without a default"
    assert not any(f.is_required() for name, f in item.items() if name != "id")
    envelope = CreditHistoryResponse.model_fields
    assert envelope["next_cursor"].annotation == Optional[str]
    assert envelope["items"].annotation == List[CreditTransactionResponse]


# ── paging ───────────────────────────────────────────────────────────────────


def test_page_is_newest_first_and_cursor_points_at_the_last_row():
    rows = [_ledger_row(i) for i in range(1, 11)]
    page = _service({"credit_transactions": rows}).list_for_user("u1", limit=3)
    assert [i.id for i in page.items] == ["10", "9", "8"]
    assert page.next_cursor == "8"


def test_the_cursor_walks_the_whole_ledger_without_repeating_or_skipping():
    rows = [_ledger_row(i) for i in range(1, 11)]
    svc = _service({"credit_transactions": rows})
    seen, cursor = [], None
    for _ in range(10):
        page = svc.list_for_user("u1", limit=3, before=cursor)
        seen.extend(i.id for i in page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [str(i) for i in range(10, 0, -1)]
    assert len(seen) == len(set(seen)), "a page boundary repeated a row"


def test_last_page_reports_no_cursor():
    rows = [_ledger_row(i) for i in range(1, 4)]
    page = _service({"credit_transactions": rows}).list_for_user("u1", limit=3)
    assert len(page.items) == 3
    assert page.next_cursor is None, "exactly-full last page must not advertise another"


def test_limit_is_clamped_rather_than_rejected():
    rows = [_ledger_row(i) for i in range(1, 200)]
    svc = _service({"credit_transactions": rows})
    assert len(svc.list_for_user("u1", limit=99999).items) == MAX_PAGE
    assert len(svc.list_for_user("u1", limit=0).items) == 1
    assert len(svc.list_for_user("u1", limit=-5).items) == 1
    assert len(svc.list_for_user("u1", limit=None).items) == DEFAULT_PAGE


def test_a_junk_cursor_is_ignored_rather_than_500ing():
    rows = [_ledger_row(i) for i in range(1, 6)]
    page = _service({"credit_transactions": rows}).list_for_user("u1", before="not-a-number")
    assert len(page.items) == 5


# ── the cursor is client text: it must never reach Postgres outside the bigint range ──
#
# 2026-12-21 (finding read-apis:3). Python ints are unbounded, so `?before=9223372036854775808`
# reached `.lt("id", …)`; Postgres cannot read that as a bigint (22003), PostgREST answered 400,
# and the service's catch-all turned a caller's typo into a retryable SYSTEM_BUSY carrying the
# raw database error, plus an ERROR with a stack (a Sentry event) per request.

_BIGINT_MAX = 2**63 - 1
_LOGGER = "app.services.credit_history_service"


def _lt_values(svc):
    return [entry[2] for entry in svc.supabase.log if entry[0] == "lt"]


@pytest.mark.parametrize("before", [
    str(_BIGINT_MAX + 1),        # the first value Postgres refuses
    "99999999999999999999",
    "9" * 5000,                  # past Python's 4300-digit int() limit: a junk cursor
])
def test_a_cursor_above_the_bigint_range_serves_the_first_page_and_never_errors(before, caplog):
    """Every row is older than such a cursor, so `id < cursor` would keep them all: the first
    page IS the answer. The literal itself is never sent."""
    rows = [_ledger_row(i) for i in range(1, 6)]
    svc = _service({"credit_transactions": rows})
    with caplog.at_level("DEBUG", logger=_LOGGER):
        page = svc.list_for_user("u1", limit=3, before=before)
    assert [i.id for i in page.items] == ["5", "4", "3"] and page.next_cursor == "3"
    assert _lt_values(svc) == [], f"an out-of-range keyset literal was sent: {_lt_values(svc)}"
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]
    assert any(r.levelname == "WARNING" for r in caplog.records), "a client error must be visible"
    assert all(len(r.getMessage()) < 400 for r in caplog.records), "the raw cursor was logged whole"


@pytest.mark.parametrize("before", [str(-_BIGINT_MAX - 2), "-5", "0"])
def test_a_cursor_below_the_first_id_is_an_empty_last_page_and_never_errors(before, caplog):
    """Ids are a bigserial starting at 1: nothing is older than a cursor below 1. The empty last
    page, without a round trip — so a value below the bigint range is never sent either."""
    svc = _service({"credit_transactions": [_ledger_row(i) for i in range(1, 6)]})
    with caplog.at_level("DEBUG", logger=_LOGGER):
        page = svc.list_for_user("u1", before=before)
    assert page.items == [] and page.next_cursor is None
    assert _lt_values(svc) == [] and svc.supabase.log == [], "no query is needed for this answer"
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]
    assert any(r.levelname == "WARNING" for r in caplog.records)


@pytest.mark.parametrize("before, expected", [
    (str(_BIGINT_MAX), _BIGINT_MAX),   # the largest id Postgres accepts is still a filter
    ("1", 1),                          # the smallest, too: it selects nothing, legitimately
    ("4", 4),
])
def test_an_in_range_cursor_is_still_a_keyset_filter(before, expected):
    svc = _service({"credit_transactions": [_ledger_row(i) for i in range(1, 6)]})
    page = svc.list_for_user("u1", before=before)
    assert _lt_values(svc) == [expected]
    assert [i.id for i in page.items] == [str(i) for i in range(min(expected - 1, 5), 0, -1)]


def test_rows_are_scoped_to_the_caller():
    """The service-role key bypasses RLS, so this in-code filter is the wall."""
    rows = [_ledger_row(1), _ledger_row(2, user_id="someone-else")]
    page = _service({"credit_transactions": rows}).list_for_user("u1")
    assert [i.id for i in page.items] == ["1"]


def test_a_malformed_row_is_skipped_without_stalling_the_cursor():
    """A skipped row must not become the cursor — that would re-request forever."""
    rows = [_ledger_row(i) for i in range(1, 6)]
    rows[-1]["id"] = None  # id=5 is unusable; it sorts last so it would be the cursor
    page = _service({"credit_transactions": rows}).list_for_user("u1", limit=2)
    assert page.next_cursor is not None
    assert all(i.id for i in page.items)


# ── failure contract ─────────────────────────────────────────────────────────


def test_a_read_failure_raises_rather_than_serving_an_empty_page():
    """An empty statement and a broken statement look identical to a user — and this is
    the screen someone opens when they already believe their credits are wrong."""
    svc = _service({"credit_transactions": []}, fail_on={"credit_transactions"})
    with pytest.raises(CreditHistoryUnavailable):
        svc.list_for_user("u1")


def test_the_unavailable_error_carries_the_failures_type_never_its_text():
    """The endpoint's error body is built from this exception, and a PostgREST error's text is
    its raw error dict. The full text goes to the ERROR log; the exception carries the TYPE,
    with the original chained for the stack."""
    svc = _service({"credit_transactions": []}, fail_on={"credit_transactions"})
    with pytest.raises(CreditHistoryUnavailable) as exc:
        svc.list_for_user("u1")
    assert str(exc.value) == "RuntimeError"
    assert "simulated outage" not in str(exc.value)
    assert isinstance(exc.value.__cause__, RuntimeError)


def test_enrichment_failures_degrade_the_row_but_never_the_page():
    """The reversal probe and the pack-name lookup are decoration on top of the ledger."""
    rows = [
        _ledger_row(1, delta=-20, reason="report_charge", ref_id="ORCL"),
        _ledger_row(2, delta=540, reason="pack_purchase", ref_id="2000000812345678",
                    granted_delta=0, purchased_delta=540),
    ]
    svc = _service(
        {"credit_transactions": rows},
        fail_on={"credit_purchases", "credit_packs"},
    )
    page = svc.list_for_user("u1")
    assert len(page.items) == 2
    pack = next(i for i in page.items if i.reason == "pack_purchase")
    assert pack.subtitle is None
    assert "2000000812345678" not in (pack.title + (pack.subtitle or ""))


# ── enrichment correctness ───────────────────────────────────────────────────


def test_a_reversed_debit_is_flagged_and_an_unreversed_one_is_not():
    charge_a = _ledger_row(1, delta=-1, reason="chat_charge")
    charge_b = _ledger_row(2, delta=-1, reason="chat_charge")
    refund = _ledger_row(3, delta=1, reason="chat_cache_hit", reverses_id=1)
    page = _service({"credit_transactions": [charge_a, charge_b, refund]}).list_for_user("u1")
    by_id = {i.id: i for i in page.items}
    assert by_id["1"].is_reversed is True
    assert by_id["2"].is_reversed is False
    assert by_id["3"].is_reversed is False, "a credit is not itself reversed"


# ── "Refunded" means the WHOLE charge came back (2026-12-21, finding read-apis:2) ──────
#
# Any row pointing at a debit used to mark it reversed. `refund_credits` writes a pointer for a
# PARTIAL refund too: a 20-credit report charged at 23:50 ET and refunded after one chat in the
# new month gets +1 back (`credit_service` relabels it 'partial': 19 still owed), and a partly
# covered clawback writes a 0/0/0 row whose `covered` is below the charge. Settled is
# SUM(delta + covered) over the pointing rows >= the charge — the RPC's own replay rule.


def _report_charge(row_id, amount=20, **over):
    return _ledger_row(row_id, delta=-amount, reason="report_charge", ref_id=f"ORCL:r{row_id}",
                       granted_delta=-amount, **over)


def _refund_of(row_id, debit_id, delta, covered=0, **over):
    return _ledger_row(row_id, delta=delta, reason="report_refund_reconciled",
                       ref_id=f"ORCL:r{debit_id}", granted_delta=delta, reverses_id=debit_id,
                       covered=covered, **over)


def _is_reversed(rows, debit_id="1"):
    page = _service({"credit_transactions": rows}).list_for_user("u1")
    return {i.id: i for i in page.items}[debit_id].is_reversed


def test_a_partial_refund_does_not_read_as_refunded():
    """🔴 The reachable case: −20 charged, +1 back. The statement must not say "Refunded" over
    the 19 credits the user is still owed."""
    assert _is_reversed([_report_charge(1), _refund_of(2, 1, delta=1)]) is False


@pytest.mark.parametrize("refunds, expected", [
    ([(20, 0)], True),            # a full refund
    ([(0, 20)], True),            # covered_by_clawback: nothing moved, the clawback paid it
    ([(0, 8)], False),            # capped_to_zero after a partial cover: 12 still owed
    ([(12, 0), (8, 0)], True),    # the owner's remainder correction adds up to the charge
    ([(5, 8), (7, 0)], True),     # credits and cover together
    ([(19, 0)], False),           # one short is still owed
    ([(25, 0)], True),            # more than the charge is (at least) settled
    ([(0, 0)], False),            # an empty pairing row gave nothing back
])
def test_settled_means_delta_plus_covered_reaches_the_charge(refunds, expected):
    rows = [_report_charge(1)]
    rows += [_refund_of(10 + n, 1, delta=d, covered=c) for n, (d, c) in enumerate(refunds)]
    assert _is_reversed(rows) is expected, refunds


def test_a_refund_of_another_debit_never_settles_this_one():
    rows = [_report_charge(1), _report_charge(2), _refund_of(3, 2, delta=20)]
    page = _service({"credit_transactions": rows}).list_for_user("u1")
    by_id = {i.id: i for i in page.items}
    assert by_id["1"].is_reversed is False
    assert by_id["2"].is_reversed is True


def test_another_users_rows_never_count_toward_the_sum():
    """IDOR + sum: a foreign +19 pointing at OUR −20, beside our own +1, adds up to 20 only if
    the probe forgot the user scope."""
    rows = [_report_charge(1), _refund_of(2, 1, delta=1),
            _refund_of(3, 1, delta=19, user_id="someone-else")]
    assert _is_reversed(rows) is False


@pytest.mark.parametrize("bad", [None, "20", 20.0, True, {"x": 1}])
def test_a_malformed_refund_amount_counts_as_nothing_and_never_sinks_the_page(bad):
    """A non-int `delta` / `covered` on a probe row reads as 0 — never as credits returned, and
    never an exception past the probe (the page is served either way)."""
    rows = [_report_charge(1), _refund_of(2, 1, delta=bad, covered=bad), _ledger_row(3)]
    page = _service({"credit_transactions": rows}).list_for_user("u1")
    assert {i.id for i in page.items} == {"1", "2", "3"}
    assert {i.id: i for i in page.items}["1"].is_reversed is False


def test_a_row_from_before_the_covered_column_still_settles_on_its_delta():
    """Pre-migration-200 rows hold `covered` 0; a probe row without the key reads as 0 too."""
    refund = _refund_of(2, 1, delta=20)
    del refund["covered"]
    assert _is_reversed([_report_charge(1), refund]) is True


# ── the fake answers only what was selected (2026-12-21 review) ──────────────
#
# The "Refunded" sums above read `delta` and `covered` off the probe's rows. They pin the probe's
# column list only because the fake, like PostgREST, answers nothing else. Checked in memory: with
# whole rows, a probe selecting only `reverses_id` (or `reverses_id, delta`) passed every test.


def test_the_fake_answers_only_the_selected_columns():
    row = {"id": 1, "user_id": "u1", "reverses_id": 7, "delta": 3, "covered": 2}

    def answer(*columns, user="u1"):
        return _FakeQuery([dict(row)], []).select(*columns).eq("user_id", user).execute().data

    assert answer("reverses_id,  delta") == [{"reverses_id": 7, "delta": 3}]
    assert answer("id", "covered") == [{"id": 1, "covered": 2}]       # several arguments
    assert answer("reverses_id, ref_id") == [{"reverses_id": 7, "ref_id": None}]  # NULL
    assert answer("*") == [row] and answer() == [row]                 # every column
    # A filter on a column the select leaves out still runs, as Postgres's WHERE does.
    assert answer("delta", user="someone-else") == []


@pytest.mark.parametrize("columns", [
    "id, given:delta",          # an alias
    "delta::text",              # a cast
    "metadata->>note",          # a JSON path
    "credit_packs(display_name)",  # an embedded resource
])
def test_the_fake_refuses_a_select_it_cannot_honour(columns):
    """Loudly, and past the service's `except Exception`: a probe that failed quietly would just
    read as "nothing refunded"."""
    with pytest.raises(pytest.fail.Exception, match="cannot honour"):
        _FakeQuery([], []).select(columns)


def test_the_page_select_carries_each_rows_date_and_its_monthly_share():
    """`created_at` and `granted_delta` reach an item only through the page's own select, and no
    test read either back through `list_for_user`: a select that dropped one stayed green while
    every row lost its date, or "15 monthly + 5 purchased" became "5 purchased"."""
    row = _ledger_row(1, delta=-20, reason="report_charge", ref_id="ORCL:r1",
                      granted_delta=-15, purchased_delta=-5)
    item = _service({"credit_transactions": [row]}).list_for_user("u1").items[0]
    assert item.created_at, "the row's date was not read"
    assert item.created_at == credit_history_service._iso(row["created_at"])
    assert item.pool_note == "15 monthly + 5 purchased"


@pytest.mark.parametrize("foreign_first", [False, True], ids=["own-row-first", "foreign-row-first"])
def test_pack_rows_resolve_their_display_name_through_credit_purchases(foreign_first):
    """Both row orders: a lookup that lost its user scope keeps whichever matching purchase it
    meets last (or first), so one of the two orders always puts the other account's pack name
    on this statement."""
    rows = [_ledger_row(1, delta=540, reason="pack_purchase", ref_id="2000000812345678",
                        granted_delta=0, purchased_delta=540)]
    # `user_id` is present because the lookup is scoped to the caller, the same
    # IDOR rule every other query in this codebase follows.
    own = {"user_id": "u1", "transaction_id": "2000000812345678",
           "product_id": "com.phan.caydex.credits.power"}
    # Another account's purchase carrying the SAME transaction id must not leak a
    # name into this user's statement.
    foreign = {"user_id": "someone-else", "transaction_id": "2000000812345678",
               "product_id": "com.phan.caydex.credits.mega"}
    svc = _service({
        "credit_transactions": rows,
        "credit_purchases": [foreign, own] if foreign_first else [own, foreign],
        "credit_packs": [
            {"product_id": "com.phan.caydex.credits.power", "display_name": "Power"},
            # The foreign purchase's pack has a name too. Without this row an unscoped lookup
            # found no name for it, the subtitle stayed "Power", and the IDOR half was vacuous.
            {"product_id": "com.phan.caydex.credits.mega", "display_name": "Mega"},
        ],
    })
    item = svc.list_for_user("u1").items[0]
    assert item.subtitle == "Power"
    assert item.pool_note == "Never expires"


def test_enrichment_never_reads_another_users_rows():
    """Both enrichment queries filter on ids; without the user scope they would be an IDOR.

    The service-role key bypasses RLS, so the in-code filter is the only wall.
    """
    charge = _ledger_row(1, delta=-1, reason="chat_charge")
    # Another account's refund pointing at OUR debit id must not mark it reversed.
    foreign_refund = _ledger_row(2, delta=1, reason="chat_refund",
                                 user_id="someone-else", reverses_id=1)
    page = _service({"credit_transactions": [charge, foreign_refund]}).list_for_user("u1")
    assert [i.id for i in page.items] == ["1"]
    assert page.items[0].is_reversed is False


def test_no_pack_lookup_happens_when_the_page_has_no_pack_rows():
    """Two extra queries per page is fine; two extra queries per page for nothing is not."""
    svc = _service({"credit_transactions": [_ledger_row(1)]})
    svc.list_for_user("u1")
    touched = {name for kind, name, *_ in svc.supabase.log if kind == "table"}
    assert "credit_purchases" not in touched
    assert "credit_packs" not in touched


def test_no_reversal_probe_happens_when_the_page_has_no_debits():
    rows = [_ledger_row(1, delta=100, reason="monthly_reset", granted_delta=100)]
    svc = _service({"credit_transactions": rows})
    svc.list_for_user("u1")
    assert not any(kind == "in_" for kind, *_ in svc.supabase.log)
