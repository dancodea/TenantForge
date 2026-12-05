import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plan import Plan


class PlanRepository:
    """Database access for global subscription plans."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_all(self) -> Sequence[Plan]:
        """Return all plans ordered by ascending monthly price."""
        stmt = select(Plan).order_by(Plan.price_cents.asc(), Plan.code.asc())
        result = await self._session.execute(stmt)
        return result.scalars().all()

    async def get_by_id(self, plan_id: uuid.UUID) -> Plan | None:
        """Fetch a single plan by its UUID."""
        stmt = select(Plan).where(Plan.id == plan_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_code(self, code: str) -> Plan | None:
        """Fetch a single plan by its unique code."""
        stmt = select(Plan).where(Plan.code == code)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()
