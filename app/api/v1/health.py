import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError, ServiceUnavailableError
from app.core.logging import get_logger
from app.db.session import get_db
from app.repositories.plan_repository import PlanRepository
from app.schemas.plan import PlanListResponse
from app.services.plan_service import PlanService

router = APIRouter(tags=["health-and-meta"])
logger = get_logger(__name__)


@router.get("/health", summary="Liveness check")
async def liveness(
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    """Return service liveness status and version."""
    return {"status": "ok", "version": settings.app_version}


@router.get("/health/ready", summary="Readiness check")
async def readiness(request: Request) -> dict[str, object]:
    """Verify PostgreSQL and Redis connectivity before serving traffic."""
    checks: dict[str, str] = {"database": "ok", "redis": "ok"}

    session_factory: async_sessionmaker[AsyncSession] = request.app.state.db_session_factory
    try:
        async with session_factory() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        logger.warning("readiness_db_check_failed", exc_info=True)
        checks["database"] = "error"

    redis_client: Redis = request.app.state.redis
    try:
        pong = await redis_client.ping()
        if not pong:
            checks["redis"] = "error"
    except Exception:
        logger.warning("readiness_redis_check_failed", exc_info=True)
        checks["redis"] = "error"

    if any(value != "ok" for value in checks.values()):
        raise ServiceUnavailableError(
            "One or more backing services are unavailable.",
            details={"checks": checks},
        )

    return {"status": "ready", "checks": checks}


@router.get("/metrics", summary="Prometheus metrics", include_in_schema=True)
async def metrics(
    settings: Annotated[Settings, Depends(get_settings)],
    x_metrics_token: Annotated[str | None, Header(alias="X-Metrics-Token")] = None,
) -> Response:
    """Expose Prometheus metrics protected by a static token header."""
    if not x_metrics_token:
        raise AuthenticationError(
            "Missing metrics token.",
            code="unauthenticated",
        )
    if not hmac.compare_digest(x_metrics_token, settings.metrics_token):
        raise AuthenticationError(
            "Invalid metrics token.",
            code="invalid_credentials",
        )
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/plans", response_model=PlanListResponse, summary="List subscription plans")
async def list_plans(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanListResponse:
    """List available subscription plans with pricing and limits."""
    service = PlanService(PlanRepository(db))
    return await service.list_plans()
