import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.refresh_token import RefreshToken


class RefreshTokenRepository:
    """Database access for refresh tokens and session families."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, token: RefreshToken) -> RefreshToken:
        """Persist a new refresh token row."""
        self._session.add(token)
        await self._session.flush()
        return token

    async def get_by_token_hash_for_update(self, token_hash: str) -> RefreshToken | None:
        """Fetch a refresh token by SHA-256 hash with a row-level lock."""
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def revoke_family(self, family_id: uuid.UUID, revoked_at: datetime) -> int:
        """Revoke all active tokens in a session family."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
            .returning(RefreshToken.id)
        )
        result = await self._session.execute(stmt)
        return len(result.scalars().all())

    async def revoke_all_for_user(
        self,
        user_id: uuid.UUID,
        revoked_at: datetime,
    ) -> list[uuid.UUID]:
        """Revoke every active session family for a user and return their family IDs."""
        active_stmt = (
            select(RefreshToken.family_id)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .distinct()
        )
        family_ids = list((await self._session.execute(active_stmt)).scalars().all())
        if family_ids:
            upd_stmt = (
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == user_id,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=revoked_at)
            )
            await self._session.execute(upd_stmt)
        return family_ids

    async def revoke_other_sessions_for_user(
        self,
        user_id: uuid.UUID,
        current_family_id: uuid.UUID,
        revoked_at: datetime,
    ) -> list[uuid.UUID]:
        """Revoke all active session families for a user except the current one."""
        active_stmt = (
            select(RefreshToken.family_id)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.family_id != current_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .distinct()
        )
        family_ids = list((await self._session.execute(active_stmt)).scalars().all())
        if family_ids:
            upd_stmt = (
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == user_id,
                    RefreshToken.family_id != current_family_id,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=revoked_at)
            )
            await self._session.execute(upd_stmt)
        return family_ids

    async def list_active_sessions(
        self,
        user_id: uuid.UUID,
        now: datetime,
    ) -> Sequence[RefreshToken]:
        """Return the active (non-revoked, unexpired) refresh token per family for a user."""
        stmt = (
            select(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
            .order_by(RefreshToken.last_used_at.desc().nulls_last(), RefreshToken.created_at.desc())
        )
        result = await self._session.execute(stmt)
        return result.scalars().all()

    async def revoke_user_session(
        self,
        user_id: uuid.UUID,
        family_id: uuid.UUID,
        revoked_at: datetime,
    ) -> bool:
        """Revoke a specific session belonging to a user."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
            .returning(RefreshToken.id)
        )
        result = await self._session.execute(stmt)
        return len(result.scalars().all()) > 0
