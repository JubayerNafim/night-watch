"""Stateless payload validation for the Night Watch ``/decide`` endpoint.

Scope: CONTRACT.md §1 (errors and precedence) and §2 (event schemas) only.  Every
check in this module is a pure function of the request payload.  Session- and
ledger-dependent checks — ``UNKNOWN_SESSION``, ``UNKNOWN_ACCOUNT``,
``PAYLOAD_MISMATCH``, ``STALE_SEQ``, ``ts`` monotonicity against session history
and ``COMPILATION_FAILED`` — belong to the engine.

The error precedence implemented here is exactly the pinned one::

    MALFORMED_JSON (parse_body) -> MISSING_FIELD (envelope first, then the
    type-specific payload) -> INVALID_FIELD -> UNKNOWN_TYPE

Type strictness follows CONTRACT.md §1: integers require ``type(v) is int`` (a
Python ``bool`` never passes), booleans require ``type(v) is bool``, strings
require ``type(v) is str``, and timestamps are ISO-8601 strings that must parse
to timezone-aware datetimes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, cast

from pydantic import ValidationError

from app.models.envelope import BaseEvent
from app.models.errors import ErrorCode, ValidationIssue
from app.models.events import EVENT_MODELS


def error_body(issue: ValidationIssue) -> dict[str, str]:
    """Return the exact wire body for a rejected request: ``{"error": "<CODE>"}``."""
    return {"error": issue.code.value}


def parse_body(body: bytes) -> dict[str, Any] | ValidationIssue:
    """Decode and parse a raw request body into a JSON object (CONTRACT.md §1).

    Invalid UTF-8, invalid JSON, and JSON whose top level is not an object all
    yield ``MALFORMED_JSON``.

    Non-standard ``NaN``/``Infinity`` literals keep the standard library's
    :func:`json.loads` semantics: they parse to floats here and are then rejected
    by the type checks in :func:`validate` (e.g. a float ``amount`` is
    ``INVALID_FIELD``).
    """
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return ValidationIssue(ErrorCode.MALFORMED_JSON, "request body is not valid UTF-8")
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        # ValueError covers JSONDecodeError and the integer-digit limit;
        # RecursionError covers pathologically nested documents.
        return ValidationIssue(ErrorCode.MALFORMED_JSON, "request body is not valid JSON")
    if not isinstance(parsed, dict):
        return ValidationIssue(ErrorCode.MALFORMED_JSON, "request body is not a JSON object")
    # JSON object keys are always strings, so this cast is sound.
    return cast("dict[str, Any]", parsed)


def validate(raw: dict[str, Any]) -> BaseEvent | ValidationIssue:
    """Validate one decoded event object and return a typed event or the first issue.

    Pinned precedence (CONTRACT.md §1): envelope ``MISSING_FIELD`` first, then the
    type-specific ``MISSING_FIELD`` checks, then ``INVALID_FIELD``, then
    ``UNKNOWN_TYPE``.  The typed event is constructed from ``EVENT_MODELS`` only
    once every check has passed.
    """
    missing = _first_missing(raw, _ENVELOPE, "")
    if missing is None:
        payload_fields = _payload_fields(raw)
        if payload_fields is not None:
            missing = _first_missing(raw, payload_fields, "")
    if missing is not None:
        return ValidationIssue(
            ErrorCode.MISSING_FIELD, f"required field is missing or null: {missing}"
        )

    problem = _first_invalid(raw, _ENVELOPE, "")
    if problem is None:
        payload_fields = _payload_fields(raw)
        if payload_fields is not None:
            problem = _first_invalid(raw, payload_fields, "")
    if problem is not None:
        return ValidationIssue(
            ErrorCode.INVALID_FIELD,
            f"invalid value for {problem.path}: expected {problem.expected}",
        )

    type_name = _declared_type(raw)
    if type_name is None:
        # Unreachable: the envelope checks above already reject a non-string type.
        return ValidationIssue(ErrorCode.INVALID_FIELD, "invalid value for type: expected a string")
    if type_name == "SESSION_START" and raw.get("seq") != 1:
        return ValidationIssue(ErrorCode.INVALID_FIELD, "SESSION_START must carry seq 1")

    model = EVENT_MODELS.get(type_name)
    if model is None:
        return ValidationIssue(ErrorCode.UNKNOWN_TYPE, f"unknown event type: {type_name}")
    try:
        return model.model_validate(raw)
    except (ValidationError, RecursionError, TypeError) as exc:
        # Fail closed: whatever the frozen models still reject is an invalid
        # field, never an unhandled 500.
        return ValidationIssue(
            ErrorCode.INVALID_FIELD, f"event does not match the {type_name} schema: {exc}"
        )


# --------------------------------------------------------------------------- #
# Declarative schema
#
# One schema drives both precedence passes: the MISSING_FIELD pass walks it for
# absent/null required values, the INVALID_FIELD pass walks it for wrong JSON
# types and invalid values.  Requirement levels mirror the frozen pydantic
# models in ``app/models/events.py`` — a field without a default is required,
# ``memo`` and ``rules[].enabled`` are the documented optional fields, and
# ``counterparty.first_seen`` is explicitly nullable ("null = never seen").
# --------------------------------------------------------------------------- #

type ScalarKind = Literal["str", "int", "pos_int", "nonneg_int", "bool", "timestamp", "date"]


@dataclass(frozen=True)
class Scalar:
    kind: ScalarKind


@dataclass(frozen=True)
class EnumOf:
    allowed: frozenset[str]


@dataclass(frozen=True)
class Field:
    name: str
    spec: Spec
    required: bool = True
    nullable: bool = False


@dataclass(frozen=True)
class Obj:
    fields: tuple[Field, ...]


@dataclass(frozen=True)
class Seq:
    item: Spec


type Spec = Scalar | EnumOf | Obj | Seq

_STR = Scalar("str")
_INT = Scalar("int")
_POS_INT = Scalar("pos_int")
_NONNEG_INT = Scalar("nonneg_int")
_BOOL = Scalar("bool")
_TS = Scalar("timestamp")
_DATE = Scalar("date")

_RAIL = EnumOf(frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"}))
_ENTRY_MODE = EnumOf(frozenset({"ONLINE", "POS"}))
_VERDICT = EnumOf(frozenset({"FRAUD", "LEGIT"}))

_CUSTOMER = Obj(
    (
        Field("id", _STR),
        Field("segment", _STR),
        Field("age_band", _STR),
        Field("avg_monthly_out", _INT),
        Field("home_geo", _STR),
        Field("account_age_days", _INT),
        Field("last_active_days", _INT),
    )
)

_COUNTERPARTY = Obj(
    (
        Field("account_id", _STR),
        Field("bank", _STR),
        Field("name", _STR),
        Field("first_seen", _DATE, required=False, nullable=True),
    )
)

_MERCHANT = Obj(
    (
        Field("id", _STR),
        Field("category", _STR),
        Field("country", _STR),
    )
)

_ACCOUNT_CONFIG = Obj(
    (
        Field("account_id", _STR),
        Field("customer_id", _STR),
        Field("balance", _NONNEG_INT),
    )
)

_DEFAULT_OUTCOME = Obj(
    (
        Field("decision", _STR),
        Field("reason", _STR),
    )
)

_RULE_SPEC = Obj(
    (
        Field("id", _STR),
        Field("priority", _INT),
        Field("enabled", _BOOL, required=False),
        Field("text", _STR),
    )
)

_RULES_CONFIG = Obj(
    (
        Field("version", _STR),
        Field("default", _DEFAULT_OUTCOME),
        Field("rules", Seq(_RULE_SPEC)),
    )
)

_SESSION_CONFIG = Obj(
    (
        Field("night_start", _TS),
        Field("night_end", _TS),
        Field("hold_capacity_per_hour", _NONNEG_INT),
        Field("gap_timeout_ms", _POS_INT),
        Field("accounts", Seq(_ACCOUNT_CONFIG)),
        Field("rules", _RULES_CONFIG),
    )
)

_ENVELOPE: Final[tuple[Field, ...]] = (
    Field("session_id", _STR),
    Field("seq", _INT),
    Field("type", _STR),
    Field("ts", _TS),
    Field("received_at", _TS),
)

_PAYLOADS: Final[dict[str, tuple[Field, ...]]] = {
    "SESSION_START": (Field("config", _SESSION_CONFIG),),
    "RULES_UPDATE": (Field("rules", _RULES_CONFIG),),
    "SESSION_END": (),
    "SALARY_CREDIT": (
        Field("customer", _CUSTOMER),
        Field("account_id", _STR),
        Field("amount", _POS_INT),
        Field("source", _STR),
    ),
    "REMITTANCE_IN": (
        Field("customer", _CUSTOMER),
        Field("account_id", _STR),
        Field("amount", _POS_INT),
        Field("source_country", _STR),
    ),
    "TRANSFER": (
        Field("customer", _CUSTOMER),
        Field("account_id", _STR),
        Field("amount", _POS_INT),
        Field("rail", _RAIL),
        Field("device_id", _STR),
        Field("geo", _STR),
        Field("counterparty", _COUNTERPARTY),
        Field("memo", _STR, required=False, nullable=True),
    ),
    "MFS_CASHOUT": (
        Field("customer", _CUSTOMER),
        Field("account_id", _STR),
        Field("amount", _POS_INT),
        Field("agent_id", _STR),
        Field("geo", _STR),
        Field("memo", _STR, required=False, nullable=True),
    ),
    "CARD_TXN": (
        Field("customer", _CUSTOMER),
        Field("account_id", _STR),
        Field("amount", _POS_INT),
        Field("card_id", _STR),
        Field("merchant", _MERCHANT),
        Field("entry_mode", _ENTRY_MODE),
    ),
    "BILL_PAY": (
        Field("customer", _CUSTOMER),
        Field("account_id", _STR),
        Field("amount", _POS_INT),
        Field("biller_category", _STR),
    ),
    "LOGIN": (
        Field("customer", _CUSTOMER),
        Field("device_id", _STR),
        Field("geo", _STR),
        Field("success", _BOOL),
    ),
    "SIM_SWAP": (Field("customer", _CUSTOMER),),
    "DEVICE_CHANGE": (
        Field("customer", _CUSTOMER),
        Field("old_device_id", _STR),
        Field("new_device_id", _STR),
    ),
    "PASSWORD_RESET": (
        Field("customer", _CUSTOMER),
        Field("device_id", _STR),
        Field("method", _STR),
    ),
    "BENEFICIARY_ADD": (
        Field("customer", _CUSTOMER),
        Field("beneficiary", _COUNTERPARTY),
    ),
    "ANALYST_VERDICT": (
        Field("ref_seq", _INT),
        Field("verdict", _VERDICT),
    ),
}

_SCALAR_EXPECTED: Final[dict[ScalarKind, str]] = {
    "str": "a string",
    "int": "an integer",
    "pos_int": "an integer greater than 0",
    "nonneg_int": "an integer greater than or equal to 0",
    "bool": "a boolean",
    "timestamp": "an ISO-8601 string carrying a UTC offset",
    "date": "an ISO-8601 calendar date (YYYY-MM-DD) or a timestamp carrying a UTC offset",
}


@dataclass(frozen=True)
class _Problem:
    path: str
    expected: str


# --------------------------------------------------------------------------- #
# Spec walkers
# --------------------------------------------------------------------------- #


def _declared_type(raw: dict[str, Any]) -> str | None:
    """Return the declared event type when it is a JSON string, else ``None``."""
    value = raw.get("type")
    if type(value) is str:
        return value
    return None


def _payload_fields(raw: dict[str, Any]) -> tuple[Field, ...] | None:
    type_name = _declared_type(raw)
    if type_name is None:
        return None
    return _PAYLOADS.get(type_name)


def _first_missing(obj: dict[str, Any], fields: tuple[Field, ...], prefix: str) -> str | None:
    """Return the path of the first absent/null required field, if any."""
    for field in fields:
        path = f"{prefix}{field.name}"
        if field.name not in obj:
            if field.required:
                return path
            continue
        value = obj[field.name]
        if value is None:
            if field.required and not field.nullable:
                return path
            continue
        nested = _first_nested_missing(value, field.spec, path)
        if nested is not None:
            return nested
    return None


def _first_nested_missing(value: Any, spec: Spec, path: str) -> str | None:
    if isinstance(spec, Obj):
        if not isinstance(value, dict):
            # Wrong container: reported by the INVALID_FIELD pass, not here.
            return None
        return _first_missing(cast("dict[str, Any]", value), spec.fields, f"{path}.")
    if isinstance(spec, Seq):
        if not isinstance(value, list):
            return None
        for index, item in enumerate(value):
            nested = _first_nested_missing(item, spec.item, f"{path}[{index}]")
            if nested is not None:
                return nested
    return None


def _first_invalid(obj: dict[str, Any], fields: tuple[Field, ...], prefix: str) -> _Problem | None:
    """Return the first wrong-typed or invalid field, if any."""
    for field in fields:
        if field.name not in obj:
            continue
        value = obj[field.name]
        path = f"{prefix}{field.name}"
        if value is None:
            if field.nullable:
                continue
            return _Problem(path, _expected(field.spec))
        problem = _first_invalid_value(value, field.spec, path)
        if problem is not None:
            return problem
    return None


def _first_invalid_value(value: Any, spec: Spec, path: str) -> _Problem | None:
    if isinstance(spec, Obj):
        if type(value) is not dict:
            return _Problem(path, "an object")
        return _first_invalid(cast("dict[str, Any]", value), spec.fields, f"{path}.")
    if isinstance(spec, Seq):
        if type(value) is not list:
            return _Problem(path, "a list")
        for index, item in enumerate(value):
            problem = _first_invalid_value(item, spec.item, f"{path}[{index}]")
            if problem is not None:
                return problem
        return None
    if _accepts(value, spec):
        return None
    return _Problem(path, _expected(spec))


def _accepts(value: Any, spec: Scalar | EnumOf) -> bool:
    if isinstance(spec, Scalar):
        return _scalar_ok(value, spec.kind)
    return type(value) is str and value in spec.allowed


def _expected(spec: Spec) -> str:
    if isinstance(spec, Scalar):
        return _SCALAR_EXPECTED[spec.kind]
    if isinstance(spec, EnumOf):
        return "one of " + ", ".join(sorted(spec.allowed))
    if isinstance(spec, Obj):
        return "an object"
    return "a list"


def _strict_int(value: object) -> int | None:
    """Return ``value`` as an int only when it is a genuine int (never a bool)."""
    if type(value) is int:
        return value
    return None


def _scalar_ok(value: object, kind: ScalarKind) -> bool:
    if kind == "str":
        return type(value) is str
    if kind == "bool":
        return type(value) is bool
    if kind == "timestamp":
        if type(value) is not str:
            return False
        return _is_aware_timestamp(value)
    if kind == "date":
        if type(value) is not str:
            return False
        return _is_date_or_timestamp(value)
    number = _strict_int(value)
    if number is None:
        return False
    if kind == "int":
        return True
    if kind == "pos_int":
        return number > 0
    return number >= 0


def _is_aware_timestamp(text: str) -> bool:
    """True iff ``text`` is an ISO-8601 string that parses to an aware datetime."""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _is_date_or_timestamp(text: str) -> bool:
    """True iff ``text`` is a bare ``YYYY-MM-DD`` date or an aware timestamp.

    ``counterparty.first_seen`` is a *date* in the problem statement (§7.6), so a
    bare calendar date is valid; a full timestamp is also accepted for robustness.
    """
    if _is_aware_timestamp(text):
        return True
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return len(text) == 10 and text[4] == "-" and text[7] == "-"
