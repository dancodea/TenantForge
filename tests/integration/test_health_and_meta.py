from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.core.config import Settings


async def test_health_liveness_returns_ok_and_request_id(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": test_settings.app_version}
    assert response.headers.get("X-Request-ID")
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


async def test_health_preserves_caller_request_id(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health", headers={"X-Request-ID": "req-custom-123"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-custom-123"


async def test_health_readiness_ok(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "redis": "ok"},
    }


async def test_health_readiness_returns_503_when_redis_fails(app: FastAPI) -> None:
    class FailingRedis:
        async def ping(self) -> bool:
            raise ConnectionError("redis down")

    original_redis = app.state.redis
    app.state.redis = FailingRedis()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            response = await ac.get("/api/v1/health/ready")
    finally:
        app.state.redis = original_redis

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "service_unavailable"
    assert body["error"]["details"]["checks"]["redis"] == "error"
    assert body["error"]["details"]["checks"]["database"] == "ok"
    assert body["error"]["request_id"]


async def test_metrics_requires_valid_token(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    missing_resp = await client.get("/api/v1/metrics")
    assert missing_resp.status_code == 401
    assert missing_resp.json()["error"]["code"] == "unauthenticated"

    wrong_resp = await client.get(
        "/api/v1/metrics",
        headers={"X-Metrics-Token": "wrong-token"},
    )
    assert wrong_resp.status_code == 401
    assert wrong_resp.json()["error"]["code"] == "invalid_credentials"

    ok_resp = await client.get(
        "/api/v1/metrics",
        headers={"X-Metrics-Token": test_settings.metrics_token},
    )
    assert ok_resp.status_code == 200
    assert "http_requests_total" in ok_resp.text or "process_" in ok_resp.text


async def test_list_plans_returns_seeded_plans(client: AsyncClient) -> None:
    response = await client.get("/api/v1/plans")
    assert response.status_code == 200
    data = response.json()["data"]
    assert [plan["code"] for plan in data] == ["free", "pro", "business"]
    assert [plan["price_cents"] for plan in data] == [0, 2900, 9900]
    assert data[0]["limits"]["projects"] == 3
    assert data[1]["limits"]["requests_per_minute"] == 600
    assert data[2]["limits"]["audit_log_retention_days"] == 365


async def test_validation_error_uses_standard_error_envelope(app: FastAPI) -> None:
    class Payload(BaseModel):
        count: int

    @app.post("/api/v1/_test-validation")
    async def _test_endpoint(payload: Payload) -> dict[str, int]:
        return {"count": payload.count}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        response = await ac.post(
            "/api/v1/_test-validation",
            json={"count": "not-an-int"},
            headers={"X-Request-ID": "req-val-400"},
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["request_id"] == "req-val-400"
    assert len(body["error"]["details"]["fields"]) == 1
    assert body["error"]["details"]["fields"][0]["loc"] == ["body", "count"]


async def test_unknown_route_returns_standard_404_envelope(client: AsyncClient) -> None:
    response = await client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["error"]["request_id"]
