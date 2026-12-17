from fastapi.testclient import TestClient

from app import main


def test_health_endpoint() -> None:
    with TestClient(main.app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "api"}


def test_readiness_endpoint_reports_ready_when_dependencies_answer(monkeypatch) -> None:
    async def available() -> None:
        return None

    monkeypatch.setattr(main, "check_database", available)
    monkeypatch.setattr(main, "check_redis", available)

    with TestClient(main.app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok", "redis": "ok"}


def test_readiness_endpoint_fails_when_database_is_unavailable(monkeypatch) -> None:
    async def unavailable() -> None:
        raise RuntimeError("database is down")

    monkeypatch.setattr(main, "check_database", unavailable)

    with TestClient(main.app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"detail": "A required application dependency is unavailable."}
