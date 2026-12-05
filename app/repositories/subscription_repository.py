import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.subscription import Subscription


class SubscriptionRepository:
    """Database access for tenant-scoped subscriptions (protected by RLS)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, subscription: Subscription) -> Subscription:
        """Persist a new subscription row."""
        self._session.add(subscription)
        await self._session.flush()
        return subscription

    async def get_active_for_org(self, org_id: uuid.UUID) -> Subscription | None:
        """Fetch the active subscription for the organization."""
        stmt = select(Subscription).where(
            Subscription.org_id == org_id,
            Subscription.status == "active",
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()
