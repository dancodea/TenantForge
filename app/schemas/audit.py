import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditLogResponse(BaseModel):
    """Single append-only audit log entry."""

    id: uuid.UUID
    org_id: uuid.UUID | None
    actor_type: str
    actor_id: uuid.UUID | None
    action: str
    resource_type: str
    resource_id: str | None
    metadata: dict[str, Any]
    ip_address: str | None
    request_id: str | None
    created_at: datetime


class AuditLogListResponse(BaseModel):
    """Keyset-paginated list of organization audit logs."""

    data: list[AuditLogResponse]
    next_cursor: str | None
    has_more: bool
