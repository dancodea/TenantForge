import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, delete, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import uuid7
from app.models.audit_log import AuditLog
from app.repositories.pagination import paginate_keyset


class AuditRepository:
    """Database access for append-only audit logs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, entry: AuditLog) -> AuditLog:
        """Persist a new audit log row in the active transaction."""
        if entry.org_id is None:
            # Platform-level rows (org_id=None) are not readable via tenant SELECT RLS,
            # so insert without RETURNING to avoid PostgreSQL's RETURNING SELECT policy check.
            if entry.id is None:
                entry.id = uuid7()
            if entry.created_at is None:
                entry.created_at = datetime.now(UTC)
            await self._session.execute(
                insert(AuditLog).values(
                    id=entry.id,
                    org_id=None,
                    actor_type=entry.actor_type,
                    actor_id=entry.actor_id,
                    action=entry.action,
                    resource_type=entry.resource_type,
                    resource_id=entry.resource_id,
                    event_metadata=entry.event_metadata,
                    ip_address=entry.ip_address,
                    request_id=entry.request_id,
                    created_at=entry.created_at,
                )
            )
            return entry

        self._session.add(entry)
        await self._session.flush()
        return entry

    async def get_by_id(self, org_id: uuid.UUID, log_id: uuid.UUID) -> AuditLog | None:
        """Fetch one audit entry inside an organization."""
        stmt = select(AuditLog).where(AuditLog.org_id == org_id, AuditLog.id == log_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _apply_filters(
        stmt: Select[Any],
        *,
        org_id: uuid.UUID,
        actor_id: uuid.UUID | None = None,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> Select[Any]:
        stmt = stmt.where(AuditLog.org_id == org_id)
        if actor_id is not None:
            stmt = stmt.where(AuditLog.actor_id == actor_id)
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        if resource_type is not None:
            stmt = stmt.where(AuditLog.resource_type == resource_type)
        if resource_id is not None:
            stmt = stmt.where(AuditLog.resource_id == resource_id)
        if start_at is not None:
            stmt = stmt.where(AuditLog.created_at >= start_at)
        if end_at is not None:
            stmt = stmt.where(AuditLog.created_at <= end_at)
        return stmt

    async def list_for_org(
        self,
        org_id: uuid.UUID,
        *,
        actor_id: uuid.UUID | None = None,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[AuditLog], str | None, bool]:
        """List audit logs using keyset pagination ordered newest-first."""
        stmt = self._apply_filters(
            select(AuditLog),
            org_id=org_id,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            start_at=start_at,
            end_at=end_at,
        ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())

        return await paginate_keyset(
            self._session,
            stmt,
            sort_col=AuditLog.created_at,
            id_col=AuditLog.id,
            limit=limit,
            cursor=cursor,
            descending=True,
            is_datetime=True,
        )

    async def iter_for_export(
        self,
        org_id: uuid.UUID,
        *,
        actor_id: uuid.UUID | None = None,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        batch_size: int = 200,
    ) -> AsyncGenerator[list[AuditLog], None]:
        """Yield batches of audit log entries without loading the whole result set into memory."""
        cursor: str | None = None
        while True:
            items, next_cursor, has_more = await self.list_for_org(
                org_id,
                actor_id=actor_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                start_at=start_at,
                end_at=end_at,
                limit=batch_size,
                cursor=cursor,
            )
            if not items:
                break
            yield items
            if not has_more or next_cursor is None:
                break
            cursor = next_cursor

    async def purge_before_for_org(self, org_id: uuid.UUID, cutoff: datetime) -> int:
        """Delete audit log rows older than cutoff for one org under retention purge flag."""
        await self._session.execute(
            text("SELECT set_config('app.audit_retention_purge', 'on', true)")
        )
        stmt = (
            delete(AuditLog)
            .where(AuditLog.org_id == org_id, AuditLog.created_at < cutoff)
            .returning(AuditLog.id)
        )
        deleted_ids = list((await self._session.execute(stmt)).scalars().all())
        return len(deleted_ids)
