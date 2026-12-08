from datetime import UTC, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.core.usage_metering import pop_dirty_usage_buckets
from app.db.session import set_tenant_context
from app.integrations.email import EmailProvider, render_email_template
from app.models.email_token import EmailToken
from app.models.organization import Organization
from app.models.plan import Plan
from app.models.subscription import Subscription
from app.repositories.usage_repository import UsageRepository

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


async def flush_usage_to_db(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
) -> int:
    """Flush dirty Redis usage buckets into usage_daily using per-org RLS context."""
    buckets = await pop_dirty_usage_buckets(redis_client)
    flushed = 0
    for org_id, day, api_key_id, metrics in buckets:
        async with session_factory() as session:
            await set_tenant_context(session, org_id)
            repo = UsageRepository(session)
            for metric_name, count in metrics.items():
                await repo.upsert_daily_metric(
                    org_id=org_id,
                    day=day,
                    metric=metric_name,
                    count=count,
                    api_key_id=api_key_id,
                )
                flushed += 1
            await session.commit()
    return flushed


async def rollup_usage_counters(ctx: dict[str, Any]) -> int:
    """Minute cron job rolling Redis usage counters into usage_daily."""
    redis_client: Redis = ctx["redis"]
    session_factory: async_sessionmaker[AsyncSession] = ctx["db_session_factory"]
    return await flush_usage_to_db(redis_client, session_factory)


async def roll_expired_subscriptions(session: AsyncSession) -> int:
    """Advance active subscriptions whose period ended, downgrading cancelled ones to Free."""
    now = datetime.now(UTC)
    free_plan = (
        await session.execute(select(Plan).where(Plan.code == "free"))
    ).scalar_one_or_none()
    if free_plan is None:
        return 0

    expired_subs = list(
        (
            await session.execute(
                select(Subscription).where(
                    Subscription.status == "active",
                    Subscription.current_period_end <= now,
                )
            )
        )
        .scalars()
        .all()
    )

    processed = 0
    for sub in expired_subs:
        if sub.cancel_at_period_end:
            sub.status = "ended"
            new_sub = Subscription(
                org_id=sub.org_id,
                plan_id=free_plan.id,
                status="active",
                current_period_start=now,
                current_period_end=now + timedelta(days=30),
                cancel_at_period_end=False,
            )
            session.add(new_sub)
            org = (
                await session.execute(select(Organization).where(Organization.id == sub.org_id))
            ).scalar_one_or_none()
            if org is not None:
                org.plan_id = free_plan.id
        else:
            new_start = sub.current_period_end
            sub.current_period_start = new_start
            sub.current_period_end = new_start + timedelta(days=30)
        processed += 1

    await session.commit()
    return processed


async def process_subscription_periods(ctx: dict[str, Any]) -> int:
    """Daily cron job advancing subscription billing periods and applying cancellations."""
    admin_factory: async_sessionmaker[AsyncSession] = ctx["admin_session_factory"]
    async with admin_factory() as session:
        return await roll_expired_subscriptions(session)
