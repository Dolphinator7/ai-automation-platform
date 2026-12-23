from fastapi.testclient import TestClient

from app.main import app
import app.main as main_module

client = TestClient(app)


def test_health_endpoint_is_liveness_without_database(monkeypatch) -> None:
    def unavailable_database():
        raise RuntimeError("database unavailable")
    monkeypatch.setattr(main_module, "SessionLocal", unavailable_database)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.json()["components"]["api"] == "healthy"


def test_ready_endpoint() -> None:
    response = client.get("/ready")
    assert response.status_code in {200, 503}
    assert response.json()["status"] in {"ready", "not_ready"}


def test_correlation_id_is_propagated_or_generated() -> None:
    propagated = client.get("/api/v1", headers={"X-Correlation-ID": "demo-corr-12"})
    assert propagated.headers["X-Correlation-ID"] == "demo-corr-12"
    generated = client.get("/api/v1")
    assert generated.headers["X-Correlation-ID"]
    invalid = client.get("/api/v1", headers={"X-Correlation-ID": "Bearer secret-token"})
    assert invalid.headers["X-Correlation-ID"] != "Bearer secret-token"


def test_secret_like_correlation_is_not_persistable() -> None:
    from app.api.routes.webhooks import normalize_correlation_id
    import pytest
    with pytest.raises(ValueError):
        normalize_correlation_id("Bearer sensitive-token")
    with pytest.raises(ValueError):
        normalize_correlation_id("api_key=private-value")
