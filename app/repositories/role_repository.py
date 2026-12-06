import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.membership import Membership
from app.models.role import Role


class RoleRepository:
    """Database access for tenant-scoped RBAC roles (protected by RLS)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, role: Role) -> Role:
        """Persist a new role row."""
        self._session.add(role)
        await self._session.flush()
        return role

    async def create_many(self, roles: Sequence[Role]) -> list[Role]:
        """Persist multiple role rows and flush."""
        self._session.add_all(roles)
        await self._session.flush()
        return list(roles)

    async def get_by_id(self, role_id: uuid.UUID) -> Role | None:
        """Fetch a role by ID within the active tenant context."""
        stmt = select(Role).where(Role.id == role_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_name(self, org_id: uuid.UUID, name: str) -> Role | None:
        """Fetch a role by organization and name."""
        stmt = select(Role).where(Role.org_id == org_id, Role.name == name)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_with_member_counts(self, org_id: uuid.UUID) -> list[tuple[Role, int]]:
        """List all roles in the organization with active member counts."""
        stmt = (
            select(Role, func.count(Membership.id))
            .outerjoin(
                Membership,
                (Membership.org_id == Role.org_id)
                & (Membership.role_id == Role.id)
                & (Membership.status == "active"),
            )
            .where(Role.org_id == org_id)
            .group_by(Role.id)
            .order_by(Role.is_system.desc(), Role.created_at.asc(), Role.id.asc())
        )
        result = await self._session.execute(stmt)
        return [(row[0], int(row[1])) for row in result.all()]

    async def count_members(self, org_id: uuid.UUID, role_id: uuid.UUID) -> int:
        """Count active memberships assigned to a role."""
        stmt = select(func.count(Membership.id)).where(
            Membership.org_id == org_id,
            Membership.role_id == role_id,
            Membership.status == "active",
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def delete(self, role: Role) -> None:
        """Delete a role row."""
        await self._session.delete(role)
        await self._session.flush()
