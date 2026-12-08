import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, require
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.audit import AuditLogListResponse, AuditLogResponse
from app.services.audit_service import AuditService

router = APIRouter(prefix="/organizations/{org_id}/audit-logs", tags=["audit_logs"])

_FILTER_PARAMS = frozenset(
    {"actor_id", "action", "resource_type", "resource_id", "start_date", "end_date"}
)
_LIST_PARAMS = _FILTER_PARAMS | {"limit", "cursor"}


@router.get(
    "",
    response_model=AuditLogListResponse,
    summary="List organization audit logs",
)
async def list_audit_logs(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("audit:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    actor_id: Annotated[uuid.UUID | None, Query()] = None,
    action: Annotated[str | None, Query()] = None,
    resource_type: Annotated[str | None, Query()] = None,
    resource_id: Annotated[str | None, Query()] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> AuditLogListResponse:
    """List append-only audit logs with keyset pagination and filters."""
    reject_unknown_query_params(request, _LIST_PARAMS)
    service = AuditService(db)
    return await service.list_logs(
        tenant,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        cursor=cursor,
    )


@router.get(
    "/export",
    summary="Stream audit logs as CSV",
    responses={
        200: {
            "content": {"text/csv": {}},
            "description": "Streaming CSV export of matching audit logs.",
        }
    },
)
async def export_audit_logs_csv(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("audit:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    actor_id: Annotated[uuid.UUID | None, Query()] = None,
    action: Annotated[str | None, Query()] = None,
    resource_type: Annotated[str | None, Query()] = None,
    resource_id: Annotated[str | None, Query()] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> StreamingResponse:
    """Stream filtered audit logs as a downloadable CSV without loading all rows in memory."""
    reject_unknown_query_params(request, _FILTER_PARAMS)
    AuditService._resolve_date_bounds(start_date, end_date)
    service = AuditService(db)
    return StreamingResponse(
        service.stream_csv(
            tenant,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            start_date=start_date,
            end_date=end_date,
        ),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-logs.csv"'},
    )


@router.get(
    "/{log_id}",
    response_model=AuditLogResponse,
    summary="Get a single audit log entry",
)
async def get_audit_log(
    log_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("audit:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> AuditLogResponse:
    """Return one audit log entry with full sanitized metadata."""
    service = AuditService(db)
    return await service.get_log(tenant, log_id)
