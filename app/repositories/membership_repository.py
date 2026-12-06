import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.membership import Membership
from app.models.role import Role
from app.models.user import User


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

    async def count_active_for_org(self, org_id: uuid.UUID) -> int:
        """Count active members in the organization."""
        stmt = select(func.count(Membership.id)).where(
            Membership.org_id == org_id,
            Membership.status == "active",
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def get_detail(
        self,
        org_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> tuple[Membership, User, Role] | None:
        """Fetch active membership with joined user and role details."""
        stmt = (
            select(Membership, User, Role)
            .join(User, User.id == Membership.user_id)
            .join(Role, (Role.org_id == Membership.org_id) & (Role.id == Membership.role_id))
            .where(
                Membership.org_id == org_id,
                Membership.user_id == user_id,
                Membership.status == "active",
                User.status == "active",
            )
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1], row[2]

    async def list_for_org(
        self,
        org_id: uuid.UUID,
        *,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None = None,
        query: str | None = None,
        role_name: str | None = None,
        role_id: uuid.UUID | None = None,
    ) -> list[tuple[Membership, User, Role]]:
        """List active members with keyset pagination and search/role filters."""
        stmt = (
            select(Membership, User, Role)
            .join(User, User.id == Membership.user_id)
            .join(Role, (Role.org_id == Membership.org_id) & (Role.id == Membership.role_id))
            .where(
                Membership.org_id == org_id,
                Membership.status == "active",
                User.status == "active",
            )
        )

        if query:
            pattern = f"%{query}%"
            stmt = stmt.where(or_(User.email.ilike(pattern), User.full_name.ilike(pattern)))
        if role_name:
            stmt = stmt.where(Role.name == role_name)
        if role_id is not None:
            stmt = stmt.where(Membership.role_id == role_id)
        if cursor is not None:
            cursor_joined_at, cursor_id = cursor
            stmt = stmt.where(
                or_(
                    Membership.joined_at < cursor_joined_at,
                    and_(
                        Membership.joined_at == cursor_joined_at,
                        Membership.id < cursor_id,
                    ),
                )
            )

        stmt = stmt.order_by(Membership.joined_at.desc(), Membership.id.desc()).limit(limit + 1)
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2]) for row in rows]

    async def delete(self, membership: Membership) -> None:
        """Delete a membership row."""
        await self._session.delete(membership)
        await self._session.flush()
