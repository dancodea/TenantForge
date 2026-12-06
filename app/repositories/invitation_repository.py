import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.invitation import Invitation
from app.models.role import Role


class InvitationRepository:
    """Database access for tenant-scoped invitations and SECURITY DEFINER token lookups."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, invitation: Invitation) -> Invitation:
        """Persist a new invitation row."""
        self._session.add(invitation)
        await self._session.flush()
        return invitation

    async def get_by_id(self, invitation_id: uuid.UUID) -> Invitation | None:
        """Fetch an invitation by ID within active tenant context."""
        stmt = select(Invitation).where(Invitation.id == invitation_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, invitation_id: uuid.UUID) -> Invitation | None:
        """Fetch an invitation by ID with a row lock within active tenant context."""
        stmt = select(Invitation).where(Invitation.id == invitation_id).with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_pending_for_role(
        self,
        org_id: uuid.UUID,
        role_id: uuid.UUID,
        now: datetime,
    ) -> int:
        """Count active pending invitations referencing a role."""
        stmt = select(func.count(Invitation.id)).where(
            Invitation.org_id == org_id,
            Invitation.role_id == role_id,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > now,
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def revoke_active_for_email(
        self,
        org_id: uuid.UUID,
        email: str,
        now: datetime,
    ) -> int:
        """Revoke any existing pending invitation for the same org and email."""
        stmt = (
            update(Invitation)
            .where(
                Invitation.org_id == org_id,
                Invitation.email == email,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .returning(Invitation.id)
        )
        result = await self._session.execute(stmt)
        return len(result.scalars().all())

    async def list_for_org(
        self,
        org_id: uuid.UUID,
        *,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None = None,
        status_filter: str | None = None,
        now: datetime,
    ) -> list[tuple[Invitation, Role | None]]:
        """List pending and past invitations for the organization."""
        stmt = (
            select(Invitation, Role)
            .outerjoin(Role, (Role.org_id == Invitation.org_id) & (Role.id == Invitation.role_id))
            .where(Invitation.org_id == org_id)
        )

        if status_filter == "pending":
            stmt = stmt.where(
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now,
            )
        elif status_filter == "accepted":
            stmt = stmt.where(Invitation.accepted_at.is_not(None))
        elif status_filter == "revoked":
            stmt = stmt.where(Invitation.revoked_at.is_not(None))
        elif status_filter == "expired":
            stmt = stmt.where(
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at <= now,
            )

        if cursor is not None:
            cursor_created_at, cursor_id = cursor
            stmt = stmt.where(
                or_(
                    Invitation.created_at < cursor_created_at,
                    and_(
                        Invitation.created_at == cursor_created_at,
                        Invitation.id < cursor_id,
                    ),
                )
            )

        stmt = stmt.order_by(Invitation.created_at.desc(), Invitation.id.desc()).limit(limit + 1)
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def get_by_token_hash_public(self, token_hash: str) -> dict[str, Any] | None:
        """Lookup invitation across tenants by token hash via SECURITY DEFINER function."""
        stmt = text("SELECT * FROM tf_get_invitation_by_token_hash(:token_hash)")
        row = (await self._session.execute(stmt, {"token_hash": token_hash})).mappings().first()
        return dict(row) if row is not None else None

    async def list_pending_for_email(self, email: str) -> list[dict[str, Any]]:
        """List pending invitations addressed to an email via SECURITY DEFINER function."""
        stmt = text("SELECT * FROM tf_list_user_invitations(:email)")
        rows = (await self._session.execute(stmt, {"email": email})).mappings().all()
        return [dict(row) for row in rows]
