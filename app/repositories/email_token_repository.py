import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.email_token import EmailToken


class EmailTokenRepository:
    """Database access for single-use verification and reset email tokens."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, token: EmailToken) -> EmailToken:
        """Persist a new email token row."""
        self._session.add(token)
        await self._session.flush()
        return token

    async def get_by_token_hash_for_update(
        self,
        token_hash: str,
        purpose: str,
    ) -> EmailToken | None:
        """Fetch an email token by SHA-256 hash and purpose with row-level lock."""
        stmt = (
            select(EmailToken)
            .where(
                EmailToken.token_hash == token_hash,
                EmailToken.purpose == purpose,
            )
            .with_for_update()
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def invalidate_active_for_user(
        self,
        user_id: uuid.UUID,
        purpose: str,
        now: datetime,
    ) -> int:
        """Mark all prior unused tokens for the user and purpose as consumed."""
        stmt = (
            update(EmailToken)
            .where(
                EmailToken.user_id == user_id,
                EmailToken.purpose == purpose,
                EmailToken.used_at.is_(None),
            )
            .values(used_at=now)
            .returning(EmailToken.id)
        )
        result = await self._session.execute(stmt)
        return len(result.scalars().all())
