from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator
from redis.asyncio import Redis
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.errors import register_error_handlers
from app.core.logging import AccessLogMiddleware, RequestIDMiddleware, configure_logging
from app.core.usage_metering import record_usage_metric
from app.db.session import create_db_engine, create_session_factory


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach baseline HTTP security headers to every response."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=63072000; includeSubDomains",
        )
        return response


class RateLimitAndUsageMiddleware(BaseHTTPMiddleware):
    """Attach X-RateLimit-* response headers and record tenant API usage counters."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)

        rate_headers: dict[str, str] | None = getattr(request.state, "rate_limit_headers", None)
        if rate_headers:
            for header_name, header_value in rate_headers.items():
                response.headers.setdefault(header_name, header_value)

        if getattr(request.state, "meter_usage", False):
            redis_client: Redis | None = getattr(request.app.state, "redis", None)
            org_id = getattr(request.state, "usage_org_id", None)
            api_key_id = getattr(request.state, "usage_api_key_id", None)
            if redis_client is not None and org_id is not None:
                await record_usage_metric(
                    redis_client,
                    org_id=org_id,
                    metric="api_requests",
                    api_key_id=api_key_id,
                )
                if response.status_code >= 400:
                    await record_usage_metric(
                        redis_client,
                        org_id=org_id,
                        metric="api_errors",
                        api_key_id=api_key_id,
                    )

        return response


def create_app(settings: Settings | None = None) -> FastAPI:
    """FastAPI application factory."""
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        engine = create_db_engine(app_settings)
        session_factory = create_session_factory(engine)
        redis_client = Redis.from_url(app_settings.redis_url, decode_responses=True)
        arq_pool = await create_pool(RedisSettings.from_dsn(app_settings.redis_url))

        application.state.settings = app_settings
        application.state.db_engine = engine
        application.state.db_session_factory = session_factory
        application.state.redis = redis_client
        application.state.arq_pool = arq_pool

        try:
            yield
        finally:
            await arq_pool.aclose()
            await redis_client.aclose()
            await engine.dispose()

    app = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RateLimitAndUsageMiddleware)
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIDMiddleware)

    register_error_handlers(app)

    Instrumentator(excluded_handlers=["/api/v1/metrics"]).instrument(app)

    app.include_router(api_v1_router)
    return app


app = create_app()
