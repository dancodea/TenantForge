import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.usage_daily import UsageDaily


class UsageRepository:
    """Database access for tenant-scoped daily usage counters (protected by RLS)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_daily_metric(
        self,
        *,
        org_id: uuid.UUID,
        day: date,
        metric: str,
        count: int,
        api_key_id: uuid.UUID | None,
    ) -> None:
        """Atomically add count into usage_daily using PostgreSQL ON CONFLICT."""
        stmt = pg_insert(UsageDaily).values(
            org_id=org_id,
            day=day,
            metric=metric,
            count=count,
            api_key_id=api_key_id,
        )
        upsert_stmt = stmt.on_conflict_do_update(
            constraint="uq_usage_daily_bucket",
            set_={"count": UsageDaily.count + stmt.excluded.count},
        )
        await self._session.execute(upsert_stmt)

    async def list_range(
        self,
        org_id: uuid.UUID,
        *,
        start_date: date,
        end_date: date,
    ) -> list[UsageDaily]:
        """Fetch all daily usage rows for an organization within a date range."""
        stmt = (
            select(UsageDaily)
            .where(
                UsageDaily.org_id == org_id,
                UsageDaily.day >= start_date,
                UsageDaily.day <= end_date,
            )
            .order_by(UsageDaily.day.asc(), UsageDaily.metric.asc())
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def sum_by_metric(
        self,
        org_id: uuid.UUID,
        *,
        start_date: date,
        end_date: date,
    ) -> dict[str, int]:
        """Sum persisted usage by metric over a date range."""
        stmt = (
            select(UsageDaily.metric, func.sum(UsageDaily.count))
            .where(
                UsageDaily.org_id == org_id,
                UsageDaily.day >= start_date,
                UsageDaily.day <= end_date,
            )
            .group_by(UsageDaily.metric)
        )
        rows = (await self._session.execute(stmt)).all()
        return {str(metric): int(total) for metric, total in rows if total is not None}

    async def sum_by_api_key(
        self,
        org_id: uuid.UUID,
        *,
        start_date: date,
        end_date: date,
    ) -> list[tuple[uuid.UUID | None, str, int]]:
        """Sum persisted usage grouped by api_key_id and metric."""
        stmt = (
            select(UsageDaily.api_key_id, UsageDaily.metric, func.sum(UsageDaily.count))
            .where(
                UsageDaily.org_id == org_id,
                UsageDaily.day >= start_date,
                UsageDaily.day <= end_date,
            )
            .group_by(UsageDaily.api_key_id, UsageDaily.metric)
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            (key_id, str(metric), int(total)) for key_id, metric, total in rows if total is not None
        ]
