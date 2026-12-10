"""HTTP contract tests for ``app.api.routes`` (CONTRACT §0 endpoints, §1 errors).

These tests go through the real FastAPI app so they prove both halves of the
contract: the readiness body is exactly ``{"status": "ok"}``, and every failure
of ``POST /decide`` is ``{"error": "<CODE>"}`` rather than FastAPI's own ``422``
validation payload.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def _fresh_session_id(prefix: str) -> str:
    """Return a unique session id so the shared in-memory store never collides."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _session_start(session_id: str) -> dict[str, Any]:
    """Minimal valid ``SESSION_START`` (empty ruleset, one account)."""
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-API-1", "customer_id": "C-API-1", "balance": 80000},
            ],
            "rules": {
                "version": "API-TEST",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _post_event(event: object) -> httpx.Response:
    response: httpx.Response = client.post(
        "/decide",
        content=json.dumps(event).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    return response


def _post_raw(raw: bytes) -> httpx.Response:
    response: httpx.Response = client.post(
        "/decide",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    return response


def test_health_is_exactly_ok_over_http() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_session_start_returns_200_ack() -> None:
    response = _post_event(_session_start(_fresh_session_id("S-API-START")))

    assert response.status_code == 200
    assert response.json() == ACK_BODY


def test_malformed_json_returns_400_malformed_json() -> None:
    response = _post_raw(b'{"session_id": "S-API-BAD", "seq": ')

    assert response.status_code == 400
    # A pydantic request model would have produced 422 {"detail": [...]} here.
    assert response.json() == {"error": "MALFORMED_JSON"}


def test_non_object_json_returns_400_malformed_json() -> None:
    for raw in (b"[]", b'"event"', b"null", b"7"):
        response = _post_raw(raw)

        assert response.status_code == 400
        assert response.json() == {"error": "MALFORMED_JSON"}


def test_empty_body_returns_400_malformed_json() -> None:
    response = _post_raw(b"")

    assert response.status_code == 400
    assert response.json() == {"error": "MALFORMED_JSON"}


def test_missing_required_field_returns_400_missing_field() -> None:
    response = _post_event({"session_id": _fresh_session_id("S-API-MISSING")})

    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}
