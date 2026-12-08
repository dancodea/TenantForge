from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_event import OutboxEvent


class OutboxRepository:
    """Database access for transactional outbox events."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, event: OutboxEvent) -> OutboxEvent:
        """Stage a new outbox event inside the active transaction."""
        self._session.add(event)
        await self._session.flush()
        return event

    async def fetch_unprocessed_batch(self, *, limit: int = 100) -> list[OutboxEvent]:
        """Lock and return a batch of unprocessed outbox events."""
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.processed_at.is_(None))
            .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def mark_processed(
        self,
        event: OutboxEvent,
        *,
        processed_at: datetime | None = None,
    ) -> None:
        """Mark an outbox event as processed."""
        event.processed_at = processed_at or datetime.now(UTC)
        await self._session.flush()
