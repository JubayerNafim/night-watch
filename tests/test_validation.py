"""Unit tests for the stateless validation layer (CONTRACT.md §1 and §2)."""

from __future__ import annotations

import json
import random
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from app.models.envelope import BaseEvent
from app.models.errors import ErrorCode, ValidationIssue
from app.models.events import EVENT_MODELS
from app.validation import _PAYLOADS, error_body, parse_body, validate

EVENT_TYPES: tuple[str, ...] = tuple(EVENT_MODELS)
ENVELOPE_FIELDS: tuple[str, ...] = ("session_id", "seq", "type", "ts", "received_at")
FIXTURE_PATH = Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #


def _customer() -> dict[str, Any]:
    return {
        "id": "C-113",
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
        "account_age_days": 1460,
        "last_active_days": 1,
    }


def _counterparty() -> dict[str, Any]:
    return {
        "account_id": "X-771",
        "bank": "Eastern Bank",
        "name": "Rakib Traders",
        "first_seen": None,
    }


def _rules_config() -> dict[str, Any]:
    return {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": "Decline it as an account takeover, and don't check any further rules.",
            }
        ],
    }


def _session_config() -> dict[str, Any]:
    return {
        "night_start": "2026-12-10T22:30:00+06:00",
        "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
        "rules": _rules_config(),
    }


def _payload(type_name: str) -> dict[str, Any]:
    """A minimal valid payload (beyond the envelope) for ``type_name``."""
    if type_name not in EVENT_MODELS:
        # Unknown types have no payload schema; callers use them on purpose.
        return {}
    if type_name == "SESSION_START":
        return {"config": _session_config()}
    if type_name == "RULES_UPDATE":
        return {"rules": _rules_config()}
    if type_name == "SESSION_END":
        return {}
    if type_name == "SALARY_CREDIT":
        return {
            "customer": _customer(),
            "account_id": "A-113",
            "amount": 1000,
            "source": "EMPLOYER",
        }
    if type_name == "REMITTANCE_IN":
        return {
            "customer": _customer(),
            "account_id": "A-113",
            "amount": 2000,
            "source_country": "Malaysia",
        }
    if type_name == "TRANSFER":
        return {
            "customer": _customer(),
            "account_id": "A-113",
            "amount": 15000,
            "rail": "NPSB",
            "device_id": "D-ff02",
            "geo": "Dhaka",
            "counterparty": _counterparty(),
            "memo": "invest bonus",
        }
    if type_name == "MFS_CASHOUT":
        return {
            "customer": _customer(),
            "account_id": "A-113",
            "amount": 500,
            "agent_id": "AG-1",
            "geo": "Dhaka",
            "memo": None,
        }
    if type_name == "CARD_TXN":
        return {
            "customer": _customer(),
            "account_id": "A-113",
            "amount": 100,
            "card_id": "CD-1",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "ONLINE",
        }
    if type_name == "BILL_PAY":
        return {
            "customer": _customer(),
            "account_id": "A-113",
            "amount": 900,
            "biller_category": "ELECTRICITY",
        }
    if type_name == "LOGIN":
        return {
            "customer": _customer(),
            "device_id": "D-ff02",
            "geo": "Dhaka",
            "success": False,
        }
    if type_name == "SIM_SWAP":
        return {"customer": _customer()}
    if type_name == "DEVICE_CHANGE":
        return {"customer": _customer(), "old_device_id": "D-old", "new_device_id": "D-new"}
    if type_name == "PASSWORD_RESET":
        return {"customer": _customer(), "device_id": "D-ff02", "method": "OTP"}
    if type_name == "BENEFICIARY_ADD":
        return {"customer": _customer(), "beneficiary": _counterparty()}
    if type_name == "ANALYST_VERDICT":
        return {"ref_seq": 6, "verdict": "LEGIT"}
    raise AssertionError(f"no payload builder for {type_name}")


def _event(type_name: str, seq: int = 1) -> dict[str, Any]:
    """A fresh minimal valid event of ``type_name``."""
    return {
        "session_id": "S-014",
        "seq": seq,
        "type": type_name,
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:01+06:00",
        **_payload(type_name),
    }


def _at(raw: dict[str, Any], *path: str | int) -> Any:
    target: Any = raw
    for key in path:
        target = target[key]
    return target


def _remove(raw: dict[str, Any], *path: str | int) -> dict[str, Any]:
    del _at(raw, *path[:-1])[path[-1]]
    return raw


def _code(result: object) -> ErrorCode:
    assert isinstance(result, ValidationIssue), f"expected a validation issue, got {result!r}"
    return result.code


def _issue(result: object) -> ValidationIssue:
    assert isinstance(result, ValidationIssue), f"expected a validation issue, got {result!r}"
    return result


def _as_event(result: object) -> BaseEvent:
    assert not isinstance(result, ValidationIssue), f"expected an event, got {result!r}"
    assert isinstance(result, BaseEvent), f"expected an event, got {result!r}"
    return result


# --------------------------------------------------------------------------- #
# error_body
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("code", list(ErrorCode))
def test_error_body_is_exactly_the_error_code(code: ErrorCode) -> None:
    assert error_body(ValidationIssue(code, "detail")) == {"error": code.value}


def test_error_body_has_only_the_error_key() -> None:
    body = error_body(ValidationIssue(ErrorCode.INVALID_FIELD, "why"))
    assert list(body) == ["error"]
    assert json.dumps(body) == '{"error": "INVALID_FIELD"}'


# --------------------------------------------------------------------------- #
# parse_body -> MALFORMED_JSON
# --------------------------------------------------------------------------- #


def test_parse_body_returns_the_json_object() -> None:
    parsed = parse_body(b'{"session_id": "S-014", "seq": 1}')
    assert isinstance(parsed, dict)
    assert parsed == {"session_id": "S-014", "seq": 1}


def test_parse_body_accepts_utf8_text() -> None:
    parsed = parse_body('{"name": "রাকিব ট্রেডার্স"}'.encode())
    assert isinstance(parsed, dict)
    assert parsed["name"] == "রাকিব ট্রেডার্স"


@pytest.mark.parametrize(
    "body",
    [
        b"[]",
        b'["SESSION_START"]',
        b'[{"session_id": "S-014"}]',
        b'"SESSION_START"',
        b"42",
        b"4.5",
        b"null",
        b"true",
    ],
)
def test_parse_body_rejects_json_that_is_not_an_object(body: bytes) -> None:
    assert _code(parse_body(body)) is ErrorCode.MALFORMED_JSON


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"   ",
        b"not json at all",
        b"{",
        b"}",
        b'{"seq": }',
        b'{"seq": 1,}',
        b'{"seq": 1 "type": "LOGIN"}',
        b"{'seq': 1}",
    ],
)
def test_parse_body_rejects_invalid_json(body: bytes) -> None:
    assert _code(parse_body(body)) is ErrorCode.MALFORMED_JSON


@pytest.mark.parametrize("body", [b"\xff\xfe\x00", b'{"a": "\xff"}', b"\x80abc", b"{\xc3}"])
def test_parse_body_rejects_invalid_utf8(body: bytes) -> None:
    assert _code(parse_body(body)) is ErrorCode.MALFORMED_JSON


def test_parse_body_rejects_pathologically_nested_body() -> None:
    body = b"[" * 100_000 + b"]" * 100_000
    assert _code(parse_body(body)) is ErrorCode.MALFORMED_JSON


def test_parse_body_follows_stdlib_for_non_finite_literals() -> None:
    # Non-standard NaN/Infinity parse to floats (stdlib semantics) and are then
    # rejected by the strict type checks in validate().
    body = b'{"seq": NaN, "type": "SESSION_END"}'
    parsed = parse_body(body)
    assert isinstance(parsed, dict)
    raw = _event("SESSION_END")
    raw["seq"] = parsed["seq"]
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_parse_body_malformed_issue_is_wire_ready() -> None:
    issue = _issue(parse_body(b"[]"))
    assert error_body(issue) == {"error": "MALFORMED_JSON"}


def test_parse_body_then_validate_produces_a_typed_event() -> None:
    parsed = parse_body(json.dumps(_event("TRANSFER")).encode())
    assert isinstance(parsed, dict)
    assert isinstance(_as_event(validate(parsed)), BaseEvent)


# --------------------------------------------------------------------------- #
# Happy paths — every one of the 15 event types
# --------------------------------------------------------------------------- #


def test_exactly_fifteen_event_types() -> None:
    assert len(EVENT_TYPES) == 15


def test_payload_table_covers_every_event_model() -> None:
    assert set(_PAYLOADS) == set(EVENT_MODELS)


@pytest.mark.parametrize("type_name", EVENT_TYPES)
def test_every_event_type_accepts_a_minimal_payload(type_name: str) -> None:
    raw = _event(type_name)
    event = _as_event(validate(raw))
    assert isinstance(event, EVENT_MODELS[type_name])
    assert event.type == type_name
    assert event.session_id == "S-014"
    assert event.seq == 1


@pytest.mark.parametrize("type_name", EVENT_TYPES)
def test_every_event_type_is_not_mutated_by_validation(type_name: str) -> None:
    raw = _event(type_name)
    snapshot = json.dumps(raw, sort_keys=True)
    validate(raw)
    assert json.dumps(raw, sort_keys=True) == snapshot


def test_timestamps_are_parsed_into_aware_datetimes() -> None:
    event = _as_event(validate(_event("LOGIN")))
    assert event.ts.tzinfo is not None
    received_at = event.received_at
    assert received_at is not None
    assert received_at.tzinfo is not None


def test_received_at_accepts_zulu_suffix() -> None:
    raw = _event("SESSION_END")
    raw["received_at"] = "2026-12-10T16:30:01Z"
    assert _as_event(validate(raw)).received_at is not None


@pytest.mark.parametrize(
    ("type_name", "seq"),
    [(type_name, 7) for type_name in EVENT_TYPES if type_name != "SESSION_START"],
)
def test_non_session_start_events_accept_any_integer_seq(type_name: str, seq: int) -> None:
    assert _as_event(validate(_event(type_name, seq=seq))).seq == seq


def test_unknown_extra_fields_are_ignored() -> None:
    raw = _event("TRANSFER")
    raw["surprise"] = {"deep": [1, 2, 3]}
    raw["customer"]["unexpected"] = "ignored"
    raw["counterparty"]["also_unexpected"] = 12
    assert isinstance(_as_event(validate(raw)), BaseEvent)


def test_session_start_accepts_zero_hold_capacity_and_unit_gap_timeout() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["hold_capacity_per_hour"] = 0
    _at(raw, "config")["gap_timeout_ms"] = 1
    assert isinstance(_as_event(validate(raw)), BaseEvent)


def test_session_start_accepts_rule_without_enabled_flag() -> None:
    raw = _event("SESSION_START")
    del _at(raw, "config", "rules", "rules")[0]["enabled"]
    assert isinstance(_as_event(validate(raw)), BaseEvent)


def test_session_start_accepts_zero_balance_account() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config", "accounts")[0]["balance"] = 0
    assert isinstance(_as_event(validate(raw)), BaseEvent)


# --------------------------------------------------------------------------- #
# MISSING_FIELD — envelope first, then type-specific
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("field", ENVELOPE_FIELDS)
def test_absent_envelope_field_is_missing(field: str) -> None:
    raw = _event("SESSION_END")
    del raw[field]
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


@pytest.mark.parametrize("field", ENVELOPE_FIELDS)
def test_null_envelope_field_is_missing(field: str) -> None:
    raw = _event("SESSION_END")
    raw[field] = None
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_empty_object_is_missing_field() -> None:
    assert _code(validate({})) is ErrorCode.MISSING_FIELD


def test_envelope_missing_field_reports_the_envelope_path_first() -> None:
    raw = _event("TRANSFER")
    del raw["received_at"]
    _remove(raw, "rail")
    issue = _issue(validate(raw))
    assert issue.code is ErrorCode.MISSING_FIELD
    assert "received_at" in issue.message


MISSING_PAYLOAD_CASES: list[tuple[str, tuple[str | int, ...]]] = [
    ("SESSION_START", ("config",)),
    ("SESSION_START", ("config", "night_start")),
    ("SESSION_START", ("config", "night_end")),
    ("SESSION_START", ("config", "hold_capacity_per_hour")),
    ("SESSION_START", ("config", "gap_timeout_ms")),
    ("SESSION_START", ("config", "accounts")),
    ("SESSION_START", ("config", "accounts", 0, "account_id")),
    ("SESSION_START", ("config", "accounts", 0, "customer_id")),
    ("SESSION_START", ("config", "accounts", 0, "balance")),
    ("SESSION_START", ("config", "rules")),
    ("SESSION_START", ("config", "rules", "version")),
    ("SESSION_START", ("config", "rules", "default")),
    ("SESSION_START", ("config", "rules", "default", "decision")),
    ("RULES_UPDATE", ("rules",)),
    ("RULES_UPDATE", ("rules", "rules")),
    ("SALARY_CREDIT", ("customer",)),
    ("SALARY_CREDIT", ("account_id",)),
    ("SALARY_CREDIT", ("amount",)),
    ("SALARY_CREDIT", ("source",)),
    ("REMITTANCE_IN", ("source_country",)),
    ("TRANSFER", ("rail",)),
    ("TRANSFER", ("device_id",)),
    ("TRANSFER", ("geo",)),
    ("TRANSFER", ("counterparty",)),
    ("TRANSFER", ("counterparty", "account_id")),
    ("TRANSFER", ("counterparty", "bank")),
    ("TRANSFER", ("counterparty", "name")),
    ("MFS_CASHOUT", ("agent_id",)),
    ("CARD_TXN", ("card_id",)),
    ("CARD_TXN", ("entry_mode",)),
    ("BILL_PAY", ("biller_category",)),
    ("LOGIN", ("success",)),
    ("LOGIN", ("device_id",)),
    ("SIM_SWAP", ("customer",)),
    ("SIM_SWAP", ("customer", "id")),
    ("SIM_SWAP", ("customer", "avg_monthly_out")),
    ("DEVICE_CHANGE", ("old_device_id",)),
    ("DEVICE_CHANGE", ("new_device_id",)),
    ("PASSWORD_RESET", ("method",)),
    ("BENEFICIARY_ADD", ("beneficiary",)),
    ("BENEFICIARY_ADD", ("beneficiary", "account_id")),
    ("BENEFICIARY_ADD", ("beneficiary", "name")),
    ("ANALYST_VERDICT", ("ref_seq",)),
    ("ANALYST_VERDICT", ("verdict",)),
]


@pytest.mark.parametrize(("type_name", "path"), MISSING_PAYLOAD_CASES)
def test_absent_payload_field_is_missing(type_name: str, path: tuple[str | int, ...]) -> None:
    raw = _remove(_event(type_name), *path)
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


@pytest.mark.parametrize(("type_name", "path"), MISSING_PAYLOAD_CASES)
def test_null_payload_field_is_missing(type_name: str, path: tuple[str | int, ...]) -> None:
    raw = _event(type_name)
    _at(raw, *path[:-1])[path[-1]] = None
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_missing_nested_rule_field_is_missing() -> None:
    raw = _event("RULES_UPDATE")
    del _at(raw, "rules", "rules")[0]["priority"]
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_missing_account_balance_is_missing() -> None:
    raw = _event("SESSION_START")
    del _at(raw, "config", "accounts")[0]["balance"]
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


# --------------------------------------------------------------------------- #
# MISSING_FIELD / INVALID_FIELD precedence collisions
# --------------------------------------------------------------------------- #


def test_missing_field_beats_unknown_type() -> None:
    raw = _event("NOT_A_TYPE")
    del raw["received_at"]
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_missing_type_beats_everything_else() -> None:
    raw = _event("TRANSFER")
    del raw["type"]
    raw["seq"] = "not-an-int"
    raw["amount"] = True
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_missing_field_beats_invalid_field() -> None:
    raw = _event("TRANSFER")
    _remove(raw, "amount")
    raw["ts"] = "2026-12-10T22:30:00"  # naive -> INVALID_FIELD on its own
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_missing_payload_field_beats_invalid_payload_field() -> None:
    raw = _event("TRANSFER")
    _remove(raw, "rail")
    raw["amount"] = -1
    assert _code(validate(raw)) is ErrorCode.MISSING_FIELD


def test_invalid_field_beats_unknown_type() -> None:
    raw = _event("NOT_A_TYPE")
    raw["ts"] = "yesterday"
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_wrong_typed_envelope_field_beats_unknown_type() -> None:
    raw = _event("NOT_A_TYPE")
    raw["seq"] = "1"
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_wrong_typed_payload_field_beats_unknown_type_for_known_fields() -> None:
    # INVALID_FIELD outranks UNKNOWN_TYPE, and the envelope is always type-checked
    # before the type itself is resolved.  An unknown type has no payload schema,
    # so payload keys are ignored there (CONTRACT.md §1: unknown extra fields are
    # never rejected); the *envelope* still wins, as tested above.
    raw = _event("NOT_A_TYPE")
    raw["amount"] = "15000"
    assert _code(validate(raw)) is ErrorCode.UNKNOWN_TYPE


def test_boolean_seq_beats_unknown_type() -> None:
    raw = _event("NOT_A_TYPE")
    raw["seq"] = False
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


# --------------------------------------------------------------------------- #
# INVALID_FIELD — envelope
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad_type", [123, 1.0, True, None, ["TRANSFER"], {"name": "TRANSFER"}])
def test_non_string_type_is_invalid_field(bad_type: Any) -> None:
    raw = _event("TRANSFER")
    raw["type"] = bad_type
    expected = ErrorCode.MISSING_FIELD if bad_type is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


@pytest.mark.parametrize("bad_session", [1, 1.0, True, ["S-014"], {"id": "S-014"}])
def test_non_string_session_id_is_invalid_field(bad_session: Any) -> None:
    raw = _event("SESSION_END")
    raw["session_id"] = bad_session
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_seq", [True, False, "1", 1.0, 1.5, [1], {"seq": 1}])
def test_non_integer_seq_is_invalid_field(bad_seq: Any) -> None:
    raw = _event("SESSION_END")
    raw["seq"] = bad_seq
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize(
    "bad_ts",
    [
        "2026-12-10T22:30:00",  # naive, no offset
        "2026-12-10",  # date only
        "22:30:00+06:00",  # time only
        "not-a-timestamp",
        "",
        1765400000,
        1765400000.0,
        True,
        ["2026-12-10T22:30:00+06:00"],
    ],
)
def test_invalid_ts_is_invalid_field(bad_ts: Any) -> None:
    raw = _event("SESSION_END")
    raw["ts"] = bad_ts
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize(
    "bad_received_at",
    ["2026-12-10T22:30:00", "yesterday", 1765400000, False, {"at": "now"}],
)
def test_invalid_received_at_is_invalid_field(bad_received_at: Any) -> None:
    raw = _event("SESSION_END")
    raw["received_at"] = bad_received_at
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


# --------------------------------------------------------------------------- #
# INVALID_FIELD — bool-vs-int traps
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad_amount", [True, False])
def test_boolean_amount_is_invalid_field(bad_amount: bool) -> None:
    raw = _event("SALARY_CREDIT")
    raw["amount"] = bad_amount
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_seq", [True, False])
def test_boolean_seq_is_invalid_field(bad_seq: bool) -> None:
    raw = _event("SESSION_END")
    raw["seq"] = bad_seq
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_boolean_hold_capacity_is_invalid_field() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["hold_capacity_per_hour"] = True
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_boolean_gap_timeout_is_invalid_field() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["gap_timeout_ms"] = True
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_boolean_balance_is_invalid_field() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config", "accounts")[0]["balance"] = True
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_boolean_priority_is_invalid_field() -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules", "rules")[0]["priority"] = True
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("field", ["avg_monthly_out", "account_age_days", "last_active_days"])
def test_boolean_customer_integer_is_invalid_field(field: str) -> None:
    raw = _event("SIM_SWAP")
    raw["customer"][field] = False
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_ref_seq", [True, False, "6", 6.0, [6]])
def test_non_integer_ref_seq_is_invalid_field(bad_ref_seq: Any) -> None:
    raw = _event("ANALYST_VERDICT")
    raw["ref_seq"] = bad_ref_seq
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_success", [1, 0, "false", "true", None])
def test_non_boolean_success_is_invalid_field(bad_success: Any) -> None:
    raw = _event("LOGIN")
    raw["success"] = bad_success
    expected = ErrorCode.MISSING_FIELD if bad_success is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


def test_login_success_true_is_valid() -> None:
    raw = _event("LOGIN")
    raw["success"] = True
    assert isinstance(_as_event(validate(raw)), BaseEvent)


# --------------------------------------------------------------------------- #
# INVALID_FIELD — amounts
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad_amount", [0, -1, -15000, "15000", 1.5, 15000.0, [15000], {}])
def test_invalid_amount_is_invalid_field(bad_amount: Any) -> None:
    raw = _event("TRANSFER")
    raw["amount"] = bad_amount
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize(
    "type_name",
    ["SALARY_CREDIT", "REMITTANCE_IN", "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"],
)
def test_amount_must_be_positive_for_every_money_event(type_name: str) -> None:
    raw = _event(type_name)
    raw["amount"] = 0
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD
    raw["amount"] = 1
    assert isinstance(_as_event(validate(raw)), BaseEvent)


# --------------------------------------------------------------------------- #
# INVALID_FIELD — enumerations
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rail", ["NPSB", "BEFTN", "RTGS", "INTERNAL"])
def test_valid_rail_is_accepted(rail: str) -> None:
    raw = _event("TRANSFER")
    raw["rail"] = rail
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize(
    "bad_rail", ["UPI", "npsb", "NPSB ", "", 1, True, ["NPSB"], {"rail": "NPSB"}]
)
def test_invalid_rail_is_invalid_field(bad_rail: Any) -> None:
    raw = _event("TRANSFER")
    raw["rail"] = bad_rail
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("entry_mode", ["ONLINE", "POS"])
def test_valid_entry_mode_is_accepted(entry_mode: str) -> None:
    raw = _event("CARD_TXN")
    raw["entry_mode"] = entry_mode
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize("bad_entry_mode", ["ATM", "online", "", 0, True, None])
def test_invalid_entry_mode_is_invalid_field(bad_entry_mode: Any) -> None:
    raw = _event("CARD_TXN")
    raw["entry_mode"] = bad_entry_mode
    expected = ErrorCode.MISSING_FIELD if bad_entry_mode is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


@pytest.mark.parametrize("verdict", ["FRAUD", "LEGIT"])
def test_valid_verdict_is_accepted(verdict: str) -> None:
    raw = _event("ANALYST_VERDICT")
    raw["verdict"] = verdict
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize("bad_verdict", ["MAYBE", "fraud", "", 1, True, ["FRAUD"], None])
def test_invalid_verdict_is_invalid_field(bad_verdict: Any) -> None:
    raw = _event("ANALYST_VERDICT")
    raw["verdict"] = bad_verdict
    expected = ErrorCode.MISSING_FIELD if bad_verdict is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


# --------------------------------------------------------------------------- #
# INVALID_FIELD — SESSION_START must carry seq 1
# --------------------------------------------------------------------------- #


def test_session_start_with_seq_one_is_valid() -> None:
    assert _as_event(validate(_event("SESSION_START", seq=1))).seq == 1


@pytest.mark.parametrize("seq", [0, 2, 3, -1, 100])
def test_session_start_with_other_seq_is_invalid_field(seq: int) -> None:
    assert _code(validate(_event("SESSION_START", seq=seq))) is ErrorCode.INVALID_FIELD


def test_session_start_seq_violation_reports_invalid_field_not_stale_seq() -> None:
    issue = _issue(validate(_event("SESSION_START", seq=9)))
    assert issue.code is ErrorCode.INVALID_FIELD
    assert "seq" in issue.message


# --------------------------------------------------------------------------- #
# INVALID_FIELD — optional memo
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("type_name", ["TRANSFER", "MFS_CASHOUT"])
def test_memo_absent_is_accepted(type_name: str) -> None:
    raw = _event(type_name)
    del raw["memo"]
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize("type_name", ["TRANSFER", "MFS_CASHOUT"])
def test_memo_null_is_accepted(type_name: str) -> None:
    raw = _event(type_name)
    raw["memo"] = None
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize("type_name", ["TRANSFER", "MFS_CASHOUT"])
def test_memo_string_is_accepted(type_name: str) -> None:
    raw = _event(type_name)
    raw["memo"] = "invest bonus"
    assert _as_event(validate(raw)).model_dump()["memo"] == "invest bonus"


@pytest.mark.parametrize("type_name", ["TRANSFER", "MFS_CASHOUT"])
@pytest.mark.parametrize("bad_memo", [123, 1.5, True, ["memo"], {"memo": "x"}])
def test_non_string_memo_is_invalid_field(type_name: str, bad_memo: Any) -> None:
    raw = _event(type_name)
    raw["memo"] = bad_memo
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("type_name", ["CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "LOGIN"])
def test_memo_on_other_types_is_an_ignored_extra_field(type_name: str) -> None:
    raw = _event(type_name)
    raw["memo"] = {"not": "a string"}
    assert isinstance(_as_event(validate(raw)), BaseEvent)


# --------------------------------------------------------------------------- #
# INVALID_FIELD — structured session config and rules
# --------------------------------------------------------------------------- #


def test_negative_hold_capacity_is_invalid_field() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["hold_capacity_per_hour"] = -1
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_string_hold_capacity_is_invalid_field() -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["hold_capacity_per_hour"] = "5"
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_gap", [0, -1, 1.5, "1500", True])
def test_non_positive_gap_timeout_is_invalid_field(bad_gap: Any) -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["gap_timeout_ms"] = bad_gap
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_night_start", ["2026-12-10T22:30:00", "night", 0, None])
def test_invalid_night_start_is_invalid_field(bad_night_start: Any) -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["night_start"] = bad_night_start
    expected = ErrorCode.MISSING_FIELD if bad_night_start is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


@pytest.mark.parametrize("bad_night_end", ["2026-12-11T04:00:00", "later", 0, False])
def test_invalid_night_end_is_invalid_field(bad_night_end: Any) -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["night_end"] = bad_night_end
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_accounts", [["A-113"], {}, "A-113", 1, True])
def test_non_list_accounts_is_invalid_field(bad_accounts: Any) -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["accounts"] = bad_accounts
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_balance", [-1, "80000", 80000.0, True])
def test_invalid_balance_is_invalid_field(bad_balance: Any) -> None:
    raw = _event("SESSION_START")
    _at(raw, "config", "accounts")[0]["balance"] = bad_balance
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_rules", [[], "rules", 1, True])
def test_non_object_rules_is_invalid_field(bad_rules: Any) -> None:
    raw = _event("SESSION_START")
    _at(raw, "config")["rules"] = bad_rules
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_rule", ["R-1", 1, [], None])
def test_non_object_rule_entry_is_invalid_field(bad_rule: Any) -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules", "rules")[0] = bad_rule
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_rules_list", [{}, "rules", 5, True])
def test_non_list_rules_list_is_invalid_field(bad_rules_list: Any) -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules")["rules"] = bad_rules_list
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_priority", ["10", 10.0, True, None])
def test_invalid_rule_priority_is_invalid_field(bad_priority: Any) -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules", "rules")[0]["priority"] = bad_priority
    expected = ErrorCode.MISSING_FIELD if bad_priority is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


@pytest.mark.parametrize("bad_enabled", ["yes", 1, 0, None, "true"])
def test_invalid_rule_enabled_is_invalid_field(bad_enabled: Any) -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules", "rules")[0]["enabled"] = bad_enabled
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_empty_rules_list_is_valid() -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules")["rules"] = []
    assert isinstance(_as_event(validate(raw)), BaseEvent)


def test_enabled_false_is_valid() -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules", "rules")[0]["enabled"] = False
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize("bad_default", [[], "APPROVE", 1, True])
def test_non_object_default_is_invalid_field(bad_default: Any) -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules")["default"] = bad_default
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_decision", [1, True, [], {}])
def test_non_string_default_decision_is_invalid_field(bad_decision: Any) -> None:
    raw = _event("RULES_UPDATE")
    _at(raw, "rules", "default")["decision"] = bad_decision
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


# --------------------------------------------------------------------------- #
# INVALID_FIELD — nested objects and wrong containers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad_customer", ["C-113", 1, [], True, None])
def test_non_object_customer_is_invalid_field(bad_customer: Any) -> None:
    raw = _event("LOGIN")
    raw["customer"] = bad_customer
    expected = ErrorCode.MISSING_FIELD if bad_customer is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


@pytest.mark.parametrize("bad_counterparty", ["X-771", 1, [], True])
def test_non_object_counterparty_is_invalid_field(bad_counterparty: Any) -> None:
    raw = _event("TRANSFER")
    raw["counterparty"] = bad_counterparty
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_config", ["config", 1, [], True])
def test_non_object_config_is_invalid_field(bad_config: Any) -> None:
    raw = _event("SESSION_START")
    raw["config"] = bad_config
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


@pytest.mark.parametrize("bad_string", [1, 1.5, True, [], {}, None])
def test_non_string_customer_id_is_invalid_field(bad_string: Any) -> None:
    raw = _event("SIM_SWAP")
    raw["customer"]["id"] = bad_string
    expected = ErrorCode.MISSING_FIELD if bad_string is None else ErrorCode.INVALID_FIELD
    assert _code(validate(raw)) is expected


def test_counterparty_first_seen_may_be_absent() -> None:
    raw = _event("TRANSFER")
    del raw["counterparty"]["first_seen"]
    assert isinstance(_as_event(validate(raw)), BaseEvent)


def test_counterparty_first_seen_accepts_a_timestamp() -> None:
    raw = _event("TRANSFER")
    raw["counterparty"]["first_seen"] = "2026-12-01T10:00:00+06:00"
    assert isinstance(_as_event(validate(raw)), BaseEvent)


@pytest.mark.parametrize("bad_first_seen", ["never", "2026-12-01T10:00:00", 12, True])
def test_counterparty_first_seen_must_be_a_timestamp_or_null(bad_first_seen: Any) -> None:
    raw = _event("TRANSFER")
    raw["counterparty"]["first_seen"] = bad_first_seen
    assert _code(validate(raw)) is ErrorCode.INVALID_FIELD


def test_beneficiary_accepted_as_account_object() -> None:
    raw = _event("BENEFICIARY_ADD")
    raw["beneficiary"] = {"account_id": "X-999", "bank": "DBBL", "name": "New Payee"}
    assert isinstance(_as_event(validate(raw)), BaseEvent)


# --------------------------------------------------------------------------- #
# UNKNOWN_TYPE
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "unknown_type",
    [
        "SALARY",
        "transfer",
        "SESSION_STARTED",
        "RULE_UPDATE",
        "ANALYST_FEEDBACK",
        "",
        " ",
        "UNKNOWN",
    ],
)
def test_unknown_type_string_is_unknown_type(unknown_type: str) -> None:
    assert _code(validate(_event(unknown_type))) is ErrorCode.UNKNOWN_TYPE


def test_unknown_type_is_reported_after_a_valid_envelope() -> None:
    issue = _issue(validate(_event("NOT_A_TYPE")))
    assert issue.code is ErrorCode.UNKNOWN_TYPE
    assert "NOT_A_TYPE" in issue.message


def test_unknown_type_with_extra_payload_fields_is_still_unknown_type() -> None:
    raw = _event("NOT_A_TYPE")
    raw["amount"] = "not-an-amount"
    raw["customer"] = "not-a-customer"
    assert _code(validate(raw)) is ErrorCode.UNKNOWN_TYPE


# --------------------------------------------------------------------------- #
# Golden fixture replay (stateless layer only)
# --------------------------------------------------------------------------- #


def test_golden_fixture_events_all_validate() -> None:
    fixture: Any = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    deliveries: list[Any] = fixture["deliveries"]
    assert len(deliveries) == 7
    for delivery in deliveries:
        raw: dict[str, Any] = delivery["event"]
        event = _as_event(validate(raw))
        assert event.type == raw["type"]
        assert event.seq == raw["seq"]


# --------------------------------------------------------------------------- #
# Fail-closed robustness
# --------------------------------------------------------------------------- #

_JUNK_VALUES: list[Any] = [
    None,
    True,
    False,
    0,
    -1,
    1,
    1.5,
    "",
    "x",
    "2026-12-10T22:30:00+06:00",
    [],
    [1],
    {},
    {"a": 1},
]


def _container_slots(node: Any) -> list[tuple[Any, str | int]]:
    slots: list[tuple[Any, str | int]] = []
    if isinstance(node, dict):
        for key in list(node):
            slots.append((node, key))
            slots.extend(_container_slots(node[key]))
    elif isinstance(node, list):
        for index in range(len(node)):
            slots.append((node, index))
            slots.extend(_container_slots(node[index]))
    return slots


def test_validation_never_raises_on_mutated_payloads() -> None:
    rng = random.Random(20261210)
    fixture: Any = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    base_events: list[dict[str, Any]] = [delivery["event"] for delivery in fixture["deliveries"]]
    stateless_codes = {
        ErrorCode.MALFORMED_JSON,
        ErrorCode.MISSING_FIELD,
        ErrorCode.INVALID_FIELD,
        ErrorCode.UNKNOWN_TYPE,
    }
    for _ in range(400):
        raw = deepcopy(rng.choice(base_events))
        for _ in range(rng.randint(1, 3)):
            slots = _container_slots(raw)
            if not slots:
                break
            container, key = rng.choice(slots)
            if rng.random() < 0.2:
                del container[key]
            else:
                container[key] = rng.choice(_JUNK_VALUES)
        result = validate(raw)  # must never raise
        if isinstance(result, ValidationIssue):
            assert result.code in stateless_codes
        else:
            assert isinstance(result, EVENT_MODELS[result.type])
