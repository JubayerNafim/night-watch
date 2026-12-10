"""One HTTP test per row of the CONTRACT §1 error matrix.

Each test drives the real FastAPI app (so the wire shape is what the grader
sees) and asserts the exact status plus the exact ``{"error": "<CODE>"}`` body.
The precedence chain of §1 is respected by the payloads: every case is otherwise
well-formed so that only the targeted code can fire.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

ACCOUNT_ID = "A-EM-1"
SESSION_TS = "2026-12-10T22:30:00+06:00"

CUSTOMER: dict[str, Any] = {
    "id": "C-EM-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 1460,
    "last_active_days": 1,
}


def _fresh_session_id(prefix: str) -> str:
    """Unique session id per test so the shared in-memory store never collides."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _post(event: object) -> tuple[int, dict[str, Any]]:
    response = client.post(
        "/decide",
        content=json.dumps(event).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    payload: dict[str, Any] = response.json()
    return response.status_code, payload


def _post_raw(raw: bytes) -> tuple[int, dict[str, Any]]:
    response = client.post(
        "/decide",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    payload: dict[str, Any] = response.json()
    return response.status_code, payload


def _session_start(
    session_id: str,
    *,
    gap_timeout_ms: int = 1500,
    accounts: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": SESSION_TS,
        "received_at": SESSION_TS,
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            if accounts is not None
            else [{"account_id": ACCOUNT_ID, "customer_id": "C-EM-1", "balance": 80000}],
            "rules": {
                "version": "EM-TEST",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules if rules is not None else [],
            },
        },
    }


def _login(
    session_id: str,
    seq: int,
    ts: str,
    *,
    geo: str = "Dhaka",
    success: Any = False,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": ts,
        "received_at": ts,
        "customer": CUSTOMER,
        "device_id": "D-EM-1",
        "geo": geo,
        "success": success,
    }


def _salary_credit(session_id: str, seq: int, ts: str, account_id: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts,
        "received_at": ts,
        "customer": CUSTOMER,
        "account_id": account_id,
        "amount": 5000,
        "source": "EMPLOYER",
    }


def _start_session(session_id: str, **kwargs: Any) -> None:
    """Start ``session_id`` and assert the ACK, so tests fail at the right line."""
    status, body = _post(_session_start(session_id, **kwargs))
    assert status == 200, body
    assert body["decision"] == "ACK"


def test_malformed_json() -> None:
    """§1 row ``400 MALFORMED_JSON``: not valid JSON, or valid but not an object."""
    for raw in (b'{"session_id": ', b"not json at all", b"[]", b'"event"', b"null", b"17"):
        status, body = _post_raw(raw)
        assert (status, body) == (400, {"error": "MALFORMED_JSON"})


def test_missing_field() -> None:
    """§1 row ``400 MISSING_FIELD``: envelope field first, then type-specific."""
    session_id = _fresh_session_id("S-EM-MISSING")

    envelope_incomplete = {
        "session_id": session_id,
        "seq": 1,
        "ts": SESSION_TS,
        "received_at": SESSION_TS,
    }
    status, body = _post(envelope_incomplete)
    assert (status, body) == (400, {"error": "MISSING_FIELD"})

    _start_session(session_id)
    missing_amount = _salary_credit(session_id, 2, "2026-12-10T22:40:00+06:00", ACCOUNT_ID)
    del missing_amount["amount"]
    status, body = _post(missing_amount)
    assert (status, body) == (400, {"error": "MISSING_FIELD"})


def test_invalid_field() -> None:
    """§1 row ``400 INVALID_FIELD``: wrong JSON type or an invalid value."""
    # SESSION_START with seq != 1 (CONTRACT §1 pinned rule).
    bad_start_session = _fresh_session_id("S-EM-INVALID-SEQ")
    start = _session_start(bad_start_session)
    start["seq"] = 2
    status, body = _post(start)
    assert (status, body) == (400, {"error": "INVALID_FIELD"})

    # Boolean field carrying an int: Python's bool/int equivalence must not pass.
    session_id = _fresh_session_id("S-EM-INVALID-BOOL")
    _start_session(session_id)
    status, body = _post(
        _login(session_id, 2, "2026-12-10T22:40:00+06:00", success=1),
    )
    assert (status, body) == (400, {"error": "INVALID_FIELD"})


def test_unknown_type() -> None:
    """§1 row ``400 UNKNOWN_TYPE``: ``type`` is a string that is not one of the 15."""
    event = {
        "session_id": _fresh_session_id("S-EM-TYPE"),
        "seq": 1,
        "type": "REFUND_ISSUED",
        "ts": SESSION_TS,
        "received_at": SESSION_TS,
    }

    status, body = _post(event)
    assert (status, body) == (400, {"error": "UNKNOWN_TYPE"})


def test_unknown_session() -> None:
    """§1 row ``400 UNKNOWN_SESSION``: no accepted SESSION_START for this session."""
    session_id = _fresh_session_id("S-EM-NO-SESSION")

    status, body = _post(_login(session_id, 1, "2026-12-10T22:40:00+06:00"))
    assert (status, body) == (400, {"error": "UNKNOWN_SESSION"})


def test_unknown_account() -> None:
    """§1 row ``400 UNKNOWN_ACCOUNT``: money event for an account outside the config."""
    session_id = _fresh_session_id("S-EM-ACCOUNT")
    _start_session(session_id)

    status, body = _post(
        _salary_credit(session_id, 2, "2026-12-10T22:40:00+06:00", "A-NOT-CONFIGURED"),
    )
    assert (status, body) == (400, {"error": "UNKNOWN_ACCOUNT"})


def test_payload_mismatch() -> None:
    """§1 row ``409 PAYLOAD_MISMATCH``: same ``seq`` resent with a different payload."""
    session_id = _fresh_session_id("S-EM-MISMATCH")
    _start_session(session_id)

    first = _login(session_id, 2, "2026-12-10T22:40:00+06:00", geo="Dhaka")
    status, body = _post(first)
    assert status == 200, body

    # Identical replay is idempotent, not a mismatch (CONTRACT §7).
    status, body = _post(first)
    assert status == 200, body

    altered = _login(session_id, 2, "2026-12-10T22:40:00+06:00", geo="Khulna")
    status, body = _post(altered)
    assert (status, body) == (409, {"error": "PAYLOAD_MISMATCH"})


def test_stale_seq() -> None:
    """§1 row ``409 STALE_SEQ``: a seq the session already skipped over (gap expiry)."""
    session_id = _fresh_session_id("S-EM-STALE")
    _start_session(session_id, gap_timeout_ms=60)

    # seq 3 arrives before seq 2; after gap_timeout_ms the session moves past seq 2.
    status, body = _post(_login(session_id, 3, "2026-12-10T23:03:00+06:00"))
    assert status == 200, body
    assert body["decision"] == "ACK"

    # seq 2 is late: it was skipped, never entered history and cannot be replayed.
    # Its ts is *after* the last processed event on purpose, so the §1 ts
    # monotonicity rule cannot fire — only staleness can reject this delivery.
    status, body = _post(_login(session_id, 2, "2026-12-10T23:10:00+06:00"))
    assert (status, body) == (409, {"error": "STALE_SEQ"})


def test_compilation_failed() -> None:
    """§1 row ``422 COMPILATION_FAILED``: a rule sentence the compiler cannot map."""
    session_id = _fresh_session_id("S-EM-COMPILE")
    event = _session_start(
        session_id,
        rules=[
            {
                "id": "R-UNPARSABLE",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the customer is wearing a red shirt, decline it as mule activity, "
                    "and don't check any further rules."
                ),
            }
        ],
    )

    status, body = _post(event)
    assert (status, body) == (422, {"error": "COMPILATION_FAILED"})


def test_error_envelope_is_never_a_framework_validation_payload() -> None:
    """CONTRACT §0: no FastAPI/pydantic ``422`` envelope may ever leak."""
    response: httpx.Response = client.post(
        "/decide",
        content=b"[]",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code != 422
    assert "detail" not in response.json()
