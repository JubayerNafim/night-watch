"""Edge-case validation tests (CONTRACT §1, §2).

Hard and adversarial payloads that probe the precedence chain, strict typing,
and the exact error body. Every test drives the real ``ingest`` entry point.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.engine.decide import ingest
from app.state.store import MemoryStore
from tests.conftest import (
    beneficiary_add,
    bill,
    card,
    cashout,
    login,
    remittance,
    replay,
    salary,
    session_start,
    transfer,
    verdict,
)

SID = "S-EDGE-VAL"


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b'"event"',
        b"null",
        b"17",
        b"true",
        b"",
        b"\xff\xfe",
        b'{"session_id": "S",}',
        b"not json at all",
    ],
)
def test_malformed_json_non_object_or_invalid_json(raw: bytes) -> None:
    store = MemoryStore()
    assert asyncio.run(ingest(raw, store=store)) == (400, {"error": "MALFORMED_JSON"})


def test_empty_object_is_missing_field_not_malformed() -> None:
    # `{}` is valid JSON and a valid object: it just has no required fields.
    store = MemoryStore()
    assert asyncio.run(ingest(b"{}", store=store)) == (400, {"error": "MISSING_FIELD"})


def test_missing_envelope_field_reported_first() -> None:
    event = login(SID, 1)
    del event["type"]
    (results, _) = replay([event])
    assert results == [(400, {"error": "MISSING_FIELD"})]


def test_missing_nested_customer_field() -> None:
    event = login(SID, 1)
    del event["customer"]["home_geo"]
    (results, _) = replay([event])
    assert results == [(400, {"error": "MISSING_FIELD"})]


def test_null_required_field_is_missing() -> None:
    event = login(SID, 1)
    event["customer"] = None
    (results, _) = replay([event])
    assert results == [(400, {"error": "MISSING_FIELD"})]


def test_optional_memo_may_be_null_or_absent() -> None:
    tr = transfer(SID, 2, memo=None)
    del tr["memo"]
    (results, _) = replay([session_start(SID), tr])
    assert results[0][0] == 200
    assert results[1][0] == 200


@pytest.mark.parametrize("bad_amount", [0, -1, -50000, 1.5, True, "500"])
def test_amount_must_be_a_positive_integer(bad_amount: Any) -> None:
    tr = transfer(SID, 2)
    tr["amount"] = bad_amount
    (results, _) = replay([session_start(SID), tr])
    assert results[1] == (400, {"error": "INVALID_FIELD"})


def test_null_amount_is_missing_field_not_invalid() -> None:
    tr = transfer(SID, 2)
    tr["amount"] = None
    (results, _) = replay([session_start(SID), tr])
    assert results[1] == (400, {"error": "MISSING_FIELD"})


def test_boolean_seq_is_not_an_integer() -> None:
    event = login(SID, 1)
    event["seq"] = True
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


def test_float_balance_is_invalid() -> None:
    event = session_start(
        SID, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 80000.0}]
    )
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


def test_boolean_balance_is_invalid() -> None:
    event = session_start(
        SID, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": True}]
    )
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


@pytest.mark.parametrize("bad_rail", ["SEPA", "npsb", "", 1])
def test_unknown_rail_is_invalid(bad_rail: Any) -> None:
    tr = transfer(SID, 2)
    tr["rail"] = bad_rail
    (results, _) = replay([session_start(SID), tr])
    assert results[1] == (400, {"error": "INVALID_FIELD"})


def test_null_rail_is_missing_field() -> None:
    tr = transfer(SID, 2)
    tr["rail"] = None
    (results, _) = replay([session_start(SID), tr])
    assert results[1] == (400, {"error": "MISSING_FIELD"})


@pytest.mark.parametrize(
    "bad_ts",
    ["2026-12-10 22:30:00", "22:30:00", "2026-12-10", 20261210, "not a time"],
)
def test_malformed_timestamp_is_invalid(bad_ts: Any) -> None:
    event = login(SID, 1)
    event["ts"] = bad_ts
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


def test_null_timestamp_is_missing_field() -> None:
    event = login(SID, 1)
    event["ts"] = None
    (results, _) = replay([event])
    assert results == [(400, {"error": "MISSING_FIELD"})]


def test_naive_timestamp_without_offset_is_invalid() -> None:
    event = login(SID, 1)
    event["ts"] = "2026-12-10T22:30:00"
    event["received_at"] = "2026-12-10T22:30:00"
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


def test_session_start_with_seq_not_one_is_invalid() -> None:
    event = session_start(SID)
    event["seq"] = 2
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


def test_unknown_type_string_is_rejected() -> None:
    event = login(SID, 1)
    event["type"] = "REFUND_ISSUED"
    (results, _) = replay([event])
    assert results == [(400, {"error": "UNKNOWN_TYPE"})]


def test_type_field_not_a_string_is_invalid_field_not_unknown_type() -> None:
    event = login(SID, 1)
    event["type"] = 7
    (results, _) = replay([event])
    assert results == [(400, {"error": "INVALID_FIELD"})]


def test_unknown_session_before_session_start() -> None:
    (results, _) = replay([login(SID, 1)])
    assert results == [(400, {"error": "UNKNOWN_SESSION"})]


def test_session_start_itself_does_not_require_a_session() -> None:
    (results, _) = replay([session_start(SID)])
    assert results[0][0] == 200


@pytest.mark.parametrize("builder", [transfer, cashout, card, bill, salary, remittance])
def test_unknown_account_for_every_money_type(builder: Any) -> None:
    event = builder(SID, 2, account_id="A-NOT-CONFIGURED")
    (results, _) = replay([session_start(SID), event])
    assert results[1] == (400, {"error": "UNKNOWN_ACCOUNT"})


def test_internal_transfer_unknown_counterparty_is_unknown_account() -> None:
    event = transfer(SID, 2, rail="INTERNAL", counterparty_id="A-NOT-CONFIGURED")
    (results, _) = replay([session_start(SID), event])
    assert results[1] == (400, {"error": "UNKNOWN_ACCOUNT"})


def test_beneficiary_add_never_triggers_unknown_account() -> None:
    event = beneficiary_add(SID, 2, beneficiary_id="X-EXTERNAL")
    (results, _) = replay([session_start(SID), event])
    assert results[1][0] == 200


def test_verdict_with_unknown_ref_seq_is_invalid() -> None:
    event = verdict(SID, 2, 99, "LEGIT")
    (results, _) = replay([session_start(SID), event])
    assert results[1] == (400, {"error": "INVALID_FIELD"})


@pytest.mark.parametrize("bad_verdict", ["MAYBE", "fraud", "", 1])
def test_unknown_verdict_value_is_invalid(bad_verdict: Any) -> None:
    event = verdict(SID, 2, 1, bad_verdict)
    (results, _) = replay([session_start(SID), event])
    assert results[1] == (400, {"error": "INVALID_FIELD"})


def test_unknown_extra_fields_are_ignored() -> None:
    event = login(SID, 2)
    event["surprise_field"] = {"nested": [1, 2, 3]}
    event["another"] = "value"
    (results, _) = replay([session_start(SID), event])
    assert results[0][0] == 200
    assert results[1][0] == 200
