from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import create_db_engine, create_session_factory
from app.integrations.email import get_email_provider
from app.workers.tasks import (
    process_subscription_periods,
    purge_expired_email_tokens,
    rollup_usage_counters,
    send_email_task,
    worker_heartbeat,
)

logger = get_logger(__name__)


async def startup(ctx: dict[str, Any]) -> None:
    """Initialize shared worker resources (logging, DB, admin DB, Redis, email provider)."""
    settings = get_settings()
    configure_logging(settings.log_level)

    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    admin_engine = create_async_engine(settings.admin_database_url, pool_pre_ping=True)
    admin_session_factory = create_session_factory(admin_engine)
    redis_client = Redis.from_url(settings.redis_url, decode_responses=True)

    ctx["settings"] = settings
    ctx["db_engine"] = engine
    ctx["db_session_factory"] = session_factory
    ctx["admin_db_engine"] = admin_engine
    ctx["admin_session_factory"] = admin_session_factory
    ctx["redis"] = redis_client
    ctx["email_provider"] = get_email_provider(settings)
    await worker_heartbeat(ctx)
    logger.info("arq_worker_started", email_provider=settings.email_provider)


async def shutdown(ctx: dict[str, Any]) -> None:
    """Cleanly close worker DB and Redis connections."""
    redis_client: Redis | None = ctx.get("redis")
    if redis_client is not None:
        await redis_client.aclose()

    for key in ("db_engine", "admin_db_engine"):
        engine = ctx.get(key)
        if engine is not None:
            await engine.dispose()
    logger.info("arq_worker_stopped")


class WorkerSettings:
    """ARQ worker configuration."""

    functions: ClassVar[list[Any]] = [send_email_task]
    cron_jobs: ClassVar[list[Any]] = [
        cron(worker_heartbeat, second={0, 30}),
        cron(rollup_usage_counters, second=0),
        cron(process_subscription_periods, hour=0, minute=5),
        cron(purge_expired_email_tokens, hour=3, minute=0),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    job_timeout = 60
