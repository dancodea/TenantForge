import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from arq import ArqRedis
from redis.asyncio import Redis
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.usage_metering import pop_dirty_usage_buckets
from app.db.session import set_tenant_context
from app.integrations.email import EmailProvider, render_email_template
from app.models.email_token import EmailToken
from app.models.organization import Organization
from app.models.plan import Plan
from app.models.subscription import Subscription
from app.models.webhook_delivery import WebhookDelivery
from app.repositories.audit_repository import AuditRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.usage_repository import UsageRepository
from app.repositories.webhook_repository import WebhookRepository
from app.services.webhook_service import build_webhook_envelope, deliver_webhook_once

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


async def fanout_outbox_events(
    session: AsyncSession,
    *,
    limit: int = 100,
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Convert unprocessed outbox events into webhook_deliveries rows under per-org RLS."""
    outbox_repo = OutboxRepository(session)
    webhook_repo = WebhookRepository(session)
    events = await outbox_repo.fetch_unprocessed_batch(limit=limit)
    if not events:
        return []

    created_deliveries: list[tuple[uuid.UUID, uuid.UUID]] = []
    now = datetime.now(UTC)

    for event in events:
        await set_tenant_context(session, event.org_id)
        endpoints = await webhook_repo.list_active_matching(event.org_id, event.event_type)
        envelope = build_webhook_envelope(
            event_id=event.id,
            event_type=event.event_type,
            org_id=event.org_id,
            created_at=event.created_at,
            data=event.payload,
        )
        for endpoint in endpoints:
            delivery = WebhookDelivery(
                org_id=event.org_id,
                endpoint_id=endpoint.id,
                outbox_event_id=event.id,
                event_type=event.event_type,
                payload=envelope,
                status="pending",
                attempts=0,
                next_attempt_at=now,
            )
            await webhook_repo.create_delivery(delivery)
            created_deliveries.append((delivery.id, event.org_id))

        await outbox_repo.mark_processed(event, processed_at=now)

    await session.commit()
    return created_deliveries


async def deliver_single_webhook_by_id(
    session: AsyncSession,
    *,
    delivery_id: uuid.UUID,
    org_id: uuid.UUID,
    settings: Settings,
    arq_pool: ArqRedis | None = None,
    http_client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
) -> bool:
    """Load one delivery and endpoint under RLS and perform a single delivery attempt."""
    await set_tenant_context(session, org_id)
    webhook_repo = WebhookRepository(session)
    stmt = select(WebhookDelivery).where(
        WebhookDelivery.org_id == org_id,
        WebhookDelivery.id == delivery_id,
    )
    delivery = (await session.execute(stmt)).scalar_one_or_none()
    if delivery is None or delivery.status in {"delivered", "failed"}:
        return False

    endpoint = await webhook_repo.get_endpoint(org_id, delivery.endpoint_id)
    if endpoint is None or not endpoint.is_active:
        return False

    await deliver_webhook_once(
        session,
        delivery=delivery,
        endpoint=endpoint,
        settings=settings,
        arq_pool=arq_pool,
        http_client=http_client,
        now=now,
    )
    await session.commit()
    return True


async def process_outbox_events(ctx: dict[str, Any]) -> int:
    """Worker cron job converting outbox rows into queued webhook deliveries."""
    session_factory: async_sessionmaker[AsyncSession] = ctx["db_session_factory"]
    arq_pool: ArqRedis | None = ctx.get("arq_pool")
    async with session_factory() as session:
        deliveries = await fanout_outbox_events(session)

    if arq_pool is not None:
        for delivery_id, org_id in deliveries:
            await arq_pool.enqueue_job(
                "deliver_webhook_task",
                delivery_id=str(delivery_id),
                org_id=str(org_id),
            )
    return len(deliveries)


async def deliver_webhook_task(
    ctx: dict[str, Any],
    *,
    delivery_id: str,
    org_id: str,
) -> bool:
    """ARQ task executing an outbound HTTP delivery attempt for one queued webhook."""
    session_factory: async_sessionmaker[AsyncSession] = ctx["db_session_factory"]
    settings: Settings = ctx["settings"]
    arq_pool: ArqRedis | None = ctx.get("arq_pool")
    async with session_factory() as session:
        return await deliver_single_webhook_by_id(
            session,
            delivery_id=uuid.UUID(delivery_id),
            org_id=uuid.UUID(org_id),
            settings=settings,
            arq_pool=arq_pool,
        )


async def process_due_webhook_retries(ctx: dict[str, Any]) -> int:
    """Cron job picking up due retrying/pending webhook deliveries across active orgs."""
    session_factory: async_sessionmaker[AsyncSession] = ctx["db_session_factory"]
    settings: Settings = ctx["settings"]
    arq_pool: ArqRedis | None = ctx.get("arq_pool")
    now = datetime.now(UTC)

    processed = 0
    async with session_factory() as session:
        org_ids = list(
            (await session.execute(select(Organization.id).where(Organization.status != "deleted")))
            .scalars()
            .all()
        )
        for org_id in org_ids:
            await set_tenant_context(session, org_id)
            repo = WebhookRepository(session)
            due = await repo.fetch_due_deliveries(now=now, limit=25)
            for delivery in due:
                endpoint = await repo.get_endpoint(org_id, delivery.endpoint_id)
                if endpoint is None or not endpoint.is_active:
                    continue
                await deliver_webhook_once(
                    session,
                    delivery=delivery,
                    endpoint=endpoint,
                    settings=settings,
                    arq_pool=arq_pool,
                    now=now,
                )
                processed += 1
        await session.commit()
    return processed


async def purge_expired_audit_logs_for_all_orgs(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Delete audit logs older than each organization's plan audit retention period."""
    current = now or datetime.now(UTC)
    stmt = select(Organization.id, Plan.limits).join(Plan, Organization.plan_id == Plan.id)
    rows = (await session.execute(stmt)).all()
    total_deleted = 0
    for org_id, limits in rows:
        retention_days = int((limits or {}).get("audit_log_retention_days", 7))
        cutoff = current - timedelta(days=retention_days)
        await set_tenant_context(session, org_id)
        deleted = await AuditRepository(session).purge_before_for_org(org_id, cutoff)
        total_deleted += deleted
    await session.commit()
    return total_deleted


async def purge_expired_audit_logs(ctx: dict[str, Any]) -> int:
    """Nightly cron job enforcing plan-based audit log retention windows."""
    admin_factory: async_sessionmaker[AsyncSession] = ctx["admin_session_factory"]
    async with admin_factory() as session:
        return await purge_expired_audit_logs_for_all_orgs(session)
