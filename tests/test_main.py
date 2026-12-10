"""Smoke tests for the assembled FastAPI application (CONTRACT §0)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_returns_service_info() -> None:
    response = client.get("/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["service"] == "night-watch-api"
    assert payload["status"] == "ok"
    assert isinstance(payload["uptime"], float)
    assert "timestamp" in payload


def test_health_returns_exactly_ok() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    # CONTRACT §0: the readiness body is exactly {"status": "ok"} — no uptime,
    # no timestamp, no extra keys.
    assert response.json() == {"status": "ok"}


def test_api_index_lists_contract_endpoints() -> None:
    response = client.get("/api")

    assert response.status_code == 200
    payload = response.json()
    assert payload["name"] == "night-watch-api"
    assert payload["endpoints"] == ["/health", "/decide"]


def test_unknown_route_returns_404() -> None:
    response = client.get("/does-not-exist")

    assert response.status_code == 404
