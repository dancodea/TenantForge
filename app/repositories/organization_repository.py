import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization


class OrganizationRepository:
    """Database access for global organization records."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, org_id: uuid.UUID) -> Organization | None:
        """Fetch an organization by UUID."""
        stmt = select(Organization).where(Organization.id == org_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_slug(self, slug: str) -> Organization | None:
        """Fetch an organization by unique slug."""
        stmt = select(Organization).where(Organization.slug == slug)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def user_owns_active_org(self, user_id: uuid.UUID) -> bool:
        """Return True if the user owns any non-deleted organization."""
        stmt = (
            select(Organization.id)
            .where(
                Organization.owner_id == user_id,
                Organization.status != "deleted",
            )
            .limit(1)
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def list_for_user(self, user_id: uuid.UUID) -> list[dict[str, Any]]:
        """List non-deleted organizations a user belongs to via SECURITY DEFINER lookup."""
        stmt = text("SELECT * FROM tf_list_user_organizations(:user_id)")
        result = await self._session.execute(stmt, {"user_id": user_id})
        return [dict(row) for row in result.mappings().all()]

    async def create(self, org: Organization) -> Organization:
        """Persist a new organization row."""
        self._session.add(org)
        await self._session.flush()
        return org
