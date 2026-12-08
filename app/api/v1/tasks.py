import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_redis, require
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.task import (
    AssignTaskRequest,
    CreateTaskRequest,
    TaskListResponse,
    TaskPriority,
    TaskResponse,
    TaskStatus,
    UpdateTaskRequest,
)
from app.services.task_service import TaskService

router = APIRouter(prefix="/organizations/{org_id}", tags=["tasks"])

_LIST_PROJECT_TASKS_PARAMS = frozenset(
    {"limit", "cursor", "status", "priority", "assignee_id", "due_before", "due_after", "q", "sort"}
)
_LIST_ORG_TASKS_PARAMS = _LIST_PROJECT_TASKS_PARAMS | {"project_id"}


@router.post(
    "/projects/{project_id}/tasks",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a task",
)
async def create_task(
    project_id: uuid.UUID,
    payload: CreateTaskRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("tasks:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> TaskResponse:
    """Create a task inside an active project."""
    service = TaskService(db, redis)
    return await service.create_task(tenant, project_id, payload)


@router.get(
    "/projects/{project_id}/tasks",
    response_model=TaskListResponse,
    summary="List tasks in a project",
)
async def list_project_tasks(
    project_id: uuid.UUID,
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("tasks:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    status_filter: Annotated[TaskStatus | None, Query(alias="status")] = None,
    priority: TaskPriority | None = None,
    assignee_id: uuid.UUID | None = None,
    due_before: datetime | None = None,
    due_after: datetime | None = None,
    q: str | None = None,
    sort: str = "-created_at",
) -> TaskListResponse:
    """List tasks belonging to a project with keyset pagination and filters."""
    reject_unknown_query_params(request, _LIST_PROJECT_TASKS_PARAMS)
    service = TaskService(db)
    return await service.list_project_tasks(
        tenant,
        project_id,
        limit=limit,
        cursor=cursor,
        status=status_filter,
        priority=priority,
        assignee_id=assignee_id,
        due_before=due_before,
        due_after=due_after,
        q=q,
        sort=sort,
    )


@router.get(
    "/tasks",
    response_model=TaskListResponse,
    summary="List all tasks in the organization",
)
async def list_org_tasks(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("tasks:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    project_id: uuid.UUID | None = None,
    status_filter: Annotated[TaskStatus | None, Query(alias="status")] = None,
    priority: TaskPriority | None = None,
    assignee_id: uuid.UUID | None = None,
    due_before: datetime | None = None,
    due_after: datetime | None = None,
    q: str | None = None,
    sort: str = "-created_at",
) -> TaskListResponse:
    """List tasks across all projects in the organization."""
    reject_unknown_query_params(request, _LIST_ORG_TASKS_PARAMS)
    service = TaskService(db)
    return await service.list_org_tasks(
        tenant,
        limit=limit,
        cursor=cursor,
        project_id=project_id,
        status=status_filter,
        priority=priority,
        assignee_id=assignee_id,
        due_before=due_before,
        due_after=due_after,
        q=q,
        sort=sort,
    )


@router.get(
    "/tasks/{task_id}",
    response_model=TaskResponse,
    summary="Get task details",
)
async def get_task(
    task_id: uuid.UUID,
    _tenant: Annotated[TenantPrincipal, Depends(require("tasks:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> TaskResponse:
    """Return one task by ID."""
    service = TaskService(db)
    return await service.get_task(task_id)


@router.patch(
    "/tasks/{task_id}",
    response_model=TaskResponse,
    summary="Update task",
)
async def update_task(
    task_id: uuid.UUID,
    payload: UpdateTaskRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("tasks:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> TaskResponse:
    """Partially update a task (including status transitions)."""
    service = TaskService(db)
    return await service.update_task(tenant, task_id, payload)


@router.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete task",
)
async def delete_task(
    task_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("tasks:delete", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> Response:
    """Delete a task."""
    service = TaskService(db)
    await service.delete_task(tenant, task_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/tasks/{task_id}/assign",
    response_model=TaskResponse,
    summary="Assign task to an organization member",
)
async def assign_task(
    task_id: uuid.UUID,
    payload: AssignTaskRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("tasks:write", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> TaskResponse:
    """Assign or unassign a task to a member of the same organization."""
    service = TaskService(db)
    return await service.assign_task(tenant, task_id, payload)
