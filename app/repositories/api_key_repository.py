import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api_key import ApiKey
from app.repositories.pagination import paginate_keyset


class ApiKeyRepository:
    """Database access for tenant-scoped API keys and SECURITY DEFINER prefix lookups."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, api_key: ApiKey) -> ApiKey:
        """Persist a new API key row."""
        self._session.add(api_key)
        await self._session.flush()
        return api_key

    async def get_by_id(self, key_id: uuid.UUID) -> ApiKey | None:
        """Fetch an API key by ID within active tenant context."""
        stmt = select(ApiKey).where(ApiKey.id == key_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, key_id: uuid.UUID) -> ApiKey | None:
        """Fetch an API key by ID with row lock within active tenant context."""
        stmt = select(ApiKey).where(ApiKey.id == key_id).with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_active_for_org(self, org_id: uuid.UUID, now: datetime) -> int:
        """Count non-revoked, unexpired API keys in the organization."""
        stmt = select(func.count(ApiKey.id)).where(
            ApiKey.org_id == org_id,
            ApiKey.revoked_at.is_(None),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now),
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def list_for_org(
        self,
        org_id: uuid.UUID,
        *,
        limit: int,
        cursor: str | None = None,
        include_revoked: bool = False,
    ) -> tuple[list[ApiKey], str | None, bool]:
        """List API keys in the organization with keyset pagination."""
        stmt = select(ApiKey).where(ApiKey.org_id == org_id)
        if not include_revoked:
            stmt = stmt.where(ApiKey.revoked_at.is_(None))
        return await paginate_keyset(
            self._session,
            stmt,
            sort_col=ApiKey.created_at,
            id_col=ApiKey.id,
            limit=limit,
            cursor=cursor,
            descending=True,
            is_datetime=True,
        )

    async def lookup_by_prefix_public(self, prefix: str) -> dict[str, Any] | None:
        """Lookup an API key across tenants by 8-char prefix via SECURITY DEFINER."""
        stmt = text("SELECT * FROM tf_lookup_api_key_by_prefix(:prefix)")
        row = (await self._session.execute(stmt, {"prefix": prefix})).mappings().first()
        return dict(row) if row is not None else None

    async def touch_last_used(self, key_id: uuid.UUID, used_at: datetime) -> None:
        """Update last_used_at within active tenant context."""
        stmt = update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=used_at)
        await self._session.execute(stmt)
