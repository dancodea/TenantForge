import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.repositories.pagination import paginate_keyset


class WebhookRepository:
    """Database access for tenant-scoped webhook endpoints and deliveries."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_endpoint(self, endpoint: WebhookEndpoint) -> WebhookEndpoint:
        """Persist a new webhook endpoint."""
        self._session.add(endpoint)
        await self._session.flush()
        await self._session.refresh(endpoint)
        return endpoint

    async def get_endpoint(
        self,
        org_id: uuid.UUID,
        webhook_id: uuid.UUID,
    ) -> WebhookEndpoint | None:
        """Fetch one webhook endpoint within an organization."""
        stmt = select(WebhookEndpoint).where(
            WebhookEndpoint.org_id == org_id,
            WebhookEndpoint.id == webhook_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_for_org(self, org_id: uuid.UUID) -> int:
        """Count total configured webhook endpoints in the organization."""
        stmt = select(func.count(WebhookEndpoint.id)).where(WebhookEndpoint.org_id == org_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def list_endpoints(
        self,
        org_id: uuid.UUID,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[WebhookEndpoint], str | None, bool]:
        """List organization webhook endpoints ordered newest-first."""
        stmt = (
            select(WebhookEndpoint)
            .where(WebhookEndpoint.org_id == org_id)
            .order_by(WebhookEndpoint.created_at.desc(), WebhookEndpoint.id.desc())
        )
        return await paginate_keyset(
            self._session,
            stmt,
            sort_col=WebhookEndpoint.created_at,
            id_col=WebhookEndpoint.id,
            limit=limit,
            cursor=cursor,
            descending=True,
            is_datetime=True,
        )

    async def list_active_matching(
        self,
        org_id: uuid.UUID,
        event_type: str,
    ) -> list[WebhookEndpoint]:
        """Return active endpoints in an org subscribed to event_type."""
        stmt = select(WebhookEndpoint).where(
            WebhookEndpoint.org_id == org_id,
            WebhookEndpoint.is_active.is_(True),
            WebhookEndpoint.events.contains([event_type]),
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def delete_endpoint(self, endpoint: WebhookEndpoint) -> None:
        """Delete a webhook endpoint and cascade its deliveries."""
        await self._session.delete(endpoint)
        await self._session.flush()

    async def create_delivery(self, delivery: WebhookDelivery) -> WebhookDelivery:
        """Persist a webhook delivery attempt record."""
        self._session.add(delivery)
        await self._session.flush()
        await self._session.refresh(delivery)
        return delivery

    async def get_delivery(
        self,
        org_id: uuid.UUID,
        webhook_id: uuid.UUID,
        delivery_id: uuid.UUID,
    ) -> WebhookDelivery | None:
        """Fetch a single delivery record scoped to org and endpoint."""
        stmt = select(WebhookDelivery).where(
            WebhookDelivery.org_id == org_id,
            WebhookDelivery.endpoint_id == webhook_id,
            WebhookDelivery.id == delivery_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_deliveries(
        self,
        org_id: uuid.UUID,
        webhook_id: uuid.UUID,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[WebhookDelivery], str | None, bool]:
        """List deliveries for a webhook endpoint newest-first."""
        stmt = (
            select(WebhookDelivery)
            .where(
                WebhookDelivery.org_id == org_id,
                WebhookDelivery.endpoint_id == webhook_id,
            )
            .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id.desc())
        )
        return await paginate_keyset(
            self._session,
            stmt,
            sort_col=WebhookDelivery.created_at,
            id_col=WebhookDelivery.id,
            limit=limit,
            cursor=cursor,
            descending=True,
            is_datetime=True,
        )

    async def get_delivery_counts(
        self,
        org_id: uuid.UUID,
        webhook_id: uuid.UUID,
    ) -> dict[str, int]:
        """Return delivery counts grouped by status for an endpoint."""
        stmt = (
            select(WebhookDelivery.status, func.count(WebhookDelivery.id))
            .where(
                WebhookDelivery.org_id == org_id,
                WebhookDelivery.endpoint_id == webhook_id,
            )
            .group_by(WebhookDelivery.status)
        )
        rows = (await self._session.execute(stmt)).all()
        counts = {"delivered": 0, "failed": 0, "retrying": 0, "pending": 0}
        for status_val, cnt in rows:
            counts[str(status_val)] = int(cnt)
        return counts

    async def fetch_due_deliveries(
        self,
        *,
        now: datetime,
        limit: int = 50,
    ) -> list[WebhookDelivery]:
        """Fetch pending/retrying deliveries whose next_attempt_at has arrived."""
        stmt = (
            select(WebhookDelivery)
            .where(
                WebhookDelivery.status.in_(("pending", "retrying")),
                (WebhookDelivery.next_attempt_at.is_(None))
                | (WebhookDelivery.next_attempt_at <= now),
            )
            .order_by(WebhookDelivery.created_at.asc(), WebhookDelivery.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())
