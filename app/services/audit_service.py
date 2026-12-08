from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, ValidationError
from app.models.audit_log import AuditLog
from app.models.outbox_event import OutboxEvent
from app.repositories.audit_repository import AuditRepository
from app.repositories.outbox_repository import OutboxRepository
from app.schemas.audit import AuditLogListResponse, AuditLogResponse

if TYPE_CHECKING:
    from app.api.deps import TenantPrincipal

_REDACTED_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "current_password",
        "new_password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "mfa_token",
        "secret",
        "secret_encrypted",
        "key",
        "raw_key",
        "api_key",
        "key_hash",
        "authorization",
        "recovery_codes",
    }
)


def sanitize_audit_metadata(value: Any) -> Any:
    """Recursively redact secret or token fields from audit log metadata."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            lowered = key_str.lower()
            if (
                lowered in _REDACTED_KEYS
                or lowered.endswith("_secret")
                or lowered.endswith("_token")
                or lowered.endswith("_password")
            ):
                sanitized[key_str] = "[REDACTED]"
            else:
                sanitized[key_str] = sanitize_audit_metadata(v)
        return sanitized
    if isinstance(value, list):
        return [sanitize_audit_metadata(item) for item in value]
    if isinstance(value, (uuid.UUID, datetime, date)):
        return str(value)
    return value


async def record_audit_event(
    session: AsyncSession,
    *,
    org_id: uuid.UUID | None,
    actor_type: str,
    actor_id: uuid.UUID | None,
    action: str,
    resource_type: str,
    resource_id: uuid.UUID | str | None = None,
    metadata: dict[str, Any] | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> AuditLog:
    """Write an append-only audit log entry inside the active DB transaction."""
    ctx_vars = structlog.contextvars.get_contextvars()
    resolved_request_id = request_id or (
        str(ctx_vars["request_id"]) if ctx_vars.get("request_id") else None
    )
    resolved_ip = ip_address or (str(ctx_vars["client_ip"]) if ctx_vars.get("client_ip") else None)
    clean_metadata = sanitize_audit_metadata(metadata or {})

    entry = AuditLog(
        org_id=org_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        event_metadata=clean_metadata,
        ip_address=resolved_ip,
        request_id=resolved_request_id,
    )
    return await AuditRepository(session).create(entry)


async def record_outbox_event(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    event_type: str,
    data: dict[str, Any],
) -> OutboxEvent:
    """Stage a transactional outbox event inside the active DB transaction."""
    event = OutboxEvent(
        org_id=org_id,
        event_type=event_type,
        payload=sanitize_audit_metadata(data),
    )
    return await OutboxRepository(session).create(event)


def actor_from_tenant(tenant: TenantPrincipal) -> tuple[str, uuid.UUID | None]:
    """Extract (actor_type, actor_id) from an authenticated TenantPrincipal."""
    if tenant.kind == "api_key":
        return "api_key", tenant.api_key_id
    return "user", tenant.user_id


class AuditService:
    """Query and streaming export service for organization audit logs."""

    def __init__(self, session: AsyncSession) -> None:
        self._repo = AuditRepository(session)

    @staticmethod
    def _to_response(entry: AuditLog) -> AuditLogResponse:
        return AuditLogResponse(
            id=entry.id,
            org_id=entry.org_id,
            actor_type=entry.actor_type,
            actor_id=entry.actor_id,
            action=entry.action,
            resource_type=entry.resource_type,
            resource_id=entry.resource_id,
            metadata=entry.event_metadata,
            ip_address=entry.ip_address,
            request_id=entry.request_id,
            created_at=entry.created_at,
        )

    @staticmethod
    def _resolve_date_bounds(
        start_date: date | None,
        end_date: date | None,
    ) -> tuple[datetime | None, datetime | None]:
        if start_date and end_date and start_date > end_date:
            raise ValidationError(
                "start_date must not be after end_date.",
                details={"field": "start_date"},
            )
        start_at = datetime.combine(start_date, time.min, tzinfo=UTC) if start_date else None
        end_at = datetime.combine(end_date, time.max, tzinfo=UTC) if end_date else None
        return start_at, end_at

    async def list_logs(
        self,
        tenant: TenantPrincipal,
        *,
        actor_id: uuid.UUID | None = None,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> AuditLogListResponse:
        """List audit logs filtered by actor, action, resource, and date range."""
        start_at, end_at = self._resolve_date_bounds(start_date, end_date)
        items, next_cursor, has_more = await self._repo.list_for_org(
            tenant.org_id,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            start_at=start_at,
            end_at=end_at,
            limit=limit,
            cursor=cursor,
        )
        return AuditLogListResponse(
            data=[self._to_response(item) for item in items],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def get_log(self, tenant: TenantPrincipal, log_id: uuid.UUID) -> AuditLogResponse:
        """Fetch a single audit log entry by ID."""
        entry = await self._repo.get_by_id(tenant.org_id, log_id)
        if entry is None:
            raise NotFoundError("Audit log entry not found.")
        return self._to_response(entry)

    async def stream_csv(
        self,
        tenant: TenantPrincipal,
        *,
        actor_id: uuid.UUID | None = None,
        action: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> AsyncGenerator[str, None]:
        """Yield CSV chunks iteratively to stream audit exports without full buffering."""
        start_at, end_at = self._resolve_date_bounds(start_date, end_date)

        def _encode_row(values: list[str]) -> str:
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(values)
            return buf.getvalue()

        yield _encode_row(
            [
                "id",
                "org_id",
                "actor_type",
                "actor_id",
                "action",
                "resource_type",
                "resource_id",
                "ip_address",
                "request_id",
                "metadata",
                "created_at",
            ]
        )

        async for batch in self._repo.iter_for_export(
            tenant.org_id,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            start_at=start_at,
            end_at=end_at,
        ):
            chunk_buf = io.StringIO()
            writer = csv.writer(chunk_buf)
            for row in batch:
                writer.writerow(
                    [
                        str(row.id),
                        str(row.org_id) if row.org_id else "",
                        row.actor_type,
                        str(row.actor_id) if row.actor_id else "",
                        row.action,
                        row.resource_type,
                        row.resource_id or "",
                        row.ip_address or "",
                        row.request_id or "",
                        json.dumps(row.event_metadata, sort_keys=True, separators=(",", ":")),
                        row.created_at.isoformat(),
                    ]
                )
            yield chunk_buf.getvalue()
