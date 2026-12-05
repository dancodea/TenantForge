from datetime import UTC, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.integrations.email import EmailProvider, render_email_template
from app.models.email_token import EmailToken

logger = get_logger(__name__)


async def send_email_task(
    ctx: dict[str, Any],
    *,
    to_email: str,
    subject: str,
    template_name: str,
    context: dict[str, Any],
) -> None:
    """Render an email template and send it via the configured EmailProvider."""
    provider: EmailProvider = ctx["email_provider"]
    html_body, text_body = render_email_template(template_name, context)
    await provider.send_email(
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )


async def worker_heartbeat(ctx: dict[str, Any]) -> None:
    """Publish a worker liveness heartbeat key in Redis."""
    redis_client: Redis = ctx["redis"]
    await redis_client.set("worker:heartbeat", datetime.now(UTC).isoformat(), ex=120)


async def purge_expired_email_tokens(ctx: dict[str, Any]) -> int:
    """Delete email tokens expired more than 24 hours ago."""
    session_factory: async_sessionmaker[AsyncSession] = ctx["db_session_factory"]
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    async with session_factory() as session:
        stmt = delete(EmailToken).where(EmailToken.expires_at < cutoff).returning(EmailToken.id)
        deleted_ids = list((await session.execute(stmt)).scalars().all())
        await session.commit()
    if deleted_ids:
        logger.info("purged_expired_email_tokens", count=len(deleted_ids))
    return len(deleted_ids)
