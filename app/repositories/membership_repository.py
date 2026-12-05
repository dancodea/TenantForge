import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.membership import Membership


class MembershipRepository:
    """Database access for tenant-scoped memberships (protected by RLS)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, membership: Membership) -> Membership:
        """Persist a new membership row."""
        self._session.add(membership)
        await self._session.flush()
        return membership

    async def get_by_org_and_user(
        self,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Membership | None:
        """Fetch membership for a user inside an organization."""
        stmt = select(Membership).where(
            Membership.org_id == org_id,
            Membership.user_id == user_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()
