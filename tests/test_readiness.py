from fastapi.testclient import TestClient

from app import main


def test_readiness_returns_dependency_statuses(monkeypatch) -> None:
    async def available() -> None:
        return None

    monkeypatch.setattr(main, "check_database", available)
    monkeypatch.setattr(main, "check_redis", available)

    with TestClient(main.app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "ok",
        "redis": "ok",
    }


def test_readiness_returns_503_when_dependency_is_unavailable(monkeypatch) -> None:
    async def unavailable() -> None:
        raise RuntimeError("dependency unavailable")

    monkeypatch.setattr(main, "check_database", unavailable)
    monkeypatch.setattr(main, "check_redis", unavailable)

    with TestClient(main.app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "A required application dependency is unavailable."
    )
