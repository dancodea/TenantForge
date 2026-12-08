import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_redis, require
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.project import (
    CreateProjectRequest,
    ProjectDetailResponse,
    ProjectListResponse,
    ProjectResponse,
    UpdateProjectRequest,
)
from app.services.project_service import ProjectService

router = APIRouter(prefix="/organizations/{org_id}/projects", tags=["projects"])

_LIST_PROJECTS_PARAMS = frozenset({"limit", "cursor", "status", "q", "sort"})


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a project",
)
async def create_project(
    payload: CreateProjectRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> ProjectResponse:
    """Create a project in the organization after enforcing plan limits."""
    service = ProjectService(db, redis)
    return await service.create_project(tenant, payload)


@router.get(
    "",
    response_model=ProjectListResponse,
    summary="List projects",
)
async def list_projects(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    status_filter: Annotated[Literal["active", "archived"] | None, Query(alias="status")] = None,
    q: str | None = None,
    sort: str = "-created_at",
) -> ProjectListResponse:
    """List organization projects with keyset pagination, filtering, and sorting."""
    reject_unknown_query_params(request, _LIST_PROJECTS_PARAMS)
    service = ProjectService(db)
    return await service.list_projects(
        tenant,
        limit=limit,
        cursor=cursor,
        status=status_filter,
        q=q,
        sort=sort,
    )


@router.get(
    "/{project_id}",
    response_model=ProjectDetailResponse,
    summary="Get project details",
)
async def get_project(
    project_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> ProjectDetailResponse:
    """Return one project with task counts."""
    service = ProjectService(db)
    return await service.get_project(tenant, project_id)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Update project",
)
async def update_project(
    project_id: uuid.UUID,
    payload: UpdateProjectRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> ProjectResponse:
    """Partially update an active project."""
    service = ProjectService(db)
    return await service.update_project(tenant, project_id, payload)


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete project",
)
async def delete_project(
    project_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:delete", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> Response:
    """Delete a project and all its tasks."""
    service = ProjectService(db)
    await service.delete_project(tenant, project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{project_id}/archive",
    response_model=ProjectResponse,
    summary="Archive project",
)
async def archive_project(
    project_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> ProjectResponse:
    """Archive a project so its tasks become read-only."""
    service = ProjectService(db)
    return await service.archive_project(tenant, project_id)


@router.post(
    "/{project_id}/restore",
    response_model=ProjectResponse,
    summary="Restore project",
)
async def restore_project(
    project_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("projects:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> ProjectResponse:
    """Restore an archived project to active status."""
    service = ProjectService(db)
    return await service.restore_project(tenant, project_id)
