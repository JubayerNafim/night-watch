from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_returns_service_info() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"service": "night-watch-api", "status": "ok"}


def test_health_returns_ok() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert isinstance(payload["uptime"], float)
    assert "timestamp" in payload


def test_api_index_lists_endpoints() -> None:
    response = client.get("/api")

    assert response.status_code == 200
    payload = response.json()
    assert payload["name"] == "night-watch-api"
    assert "/health" in payload["endpoints"]


def test_unknown_route_returns_404() -> None:
    response = client.get("/does-not-exist")

    assert response.status_code == 404
