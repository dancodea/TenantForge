import uuid
from datetime import datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.errors import ConflictError, NotFoundError, UnprocessableError, ValidationError
from app.core.usage_metering import record_usage_metric
from app.models.project import Project
from app.models.task import Task
from app.repositories.membership_repository import MembershipRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.task_repository import TaskRepository
from app.schemas.task import (
    AssignTaskRequest,
    CreateTaskRequest,
    TaskListResponse,
    TaskResponse,
    UpdateTaskRequest,
)
from app.services.audit_service import actor_from_tenant, record_audit_event, record_outbox_event

ALLOWED_TASK_SORTS = frozenset({"-created_at", "created_at"})


class TaskService:
    """Business logic for project tasks."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self._session = session
        self._redis = redis
        self._projects = ProjectRepository(session)
        self._tasks = TaskRepository(session)
        self._memberships = MembershipRepository(session)

    async def _ensure_project_writable(self, project_id: uuid.UUID) -> Project:
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")
        if project.status == "archived":
            raise ConflictError("Tasks in an archived project are read-only.")
        return project

    async def _validate_assignee(self, org_id: uuid.UUID, assignee_id: uuid.UUID | None) -> None:
        if assignee_id is None:
            return
        member = await self._memberships.get_detail(org_id, assignee_id)
        if member is None:
            raise UnprocessableError(
                "Assignee must be an active member of this organization.",
                details={"field": "assignee_id"},
            )

    async def create_task(
        self,
        tenant: TenantPrincipal,
        project_id: uuid.UUID,
        payload: CreateTaskRequest,
    ) -> TaskResponse:
        """Create a task inside an active project."""
        title = payload.title.strip()
        if not title:
            raise ValidationError("Task title must not be blank.", details={"field": "title"})

        await self._ensure_project_writable(project_id)
        await self._validate_assignee(tenant.org_id, payload.assignee_id)

        task = Task(
            org_id=tenant.org_id,
            project_id=project_id,
            title=title,
            description=payload.description.strip(),
            status=payload.status,
            priority=payload.priority,
            assignee_id=payload.assignee_id,
            due_date=payload.due_date,
            created_by=tenant.user_id,
        )
        await self._tasks.create(task)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.created",
            resource_type="task",
            resource_id=task.id,
            metadata={"project_id": str(project_id), "title": task.title},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="task.created",
            data={
                "task_id": str(task.id),
                "project_id": str(project_id),
                "title": task.title,
                "status": task.status,
            },
        )
        if self._redis is not None:
            await record_usage_metric(
                self._redis,
                org_id=tenant.org_id,
                metric="tasks_created",
                api_key_id=tenant.api_key_id,
            )
        return TaskResponse.model_validate(task)

    async def list_project_tasks(
        self,
        tenant: TenantPrincipal,
        project_id: uuid.UUID,
        *,
        limit: int = 25,
        cursor: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee_id: uuid.UUID | None = None,
        due_before: datetime | None = None,
        due_after: datetime | None = None,
        q: str | None = None,
        sort: str = "-created_at",
    ) -> TaskListResponse:
        """List tasks belonging to a specific project."""
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")

        return await self.list_org_tasks(
            tenant,
            limit=limit,
            cursor=cursor,
            project_id=project_id,
            status=status,
            priority=priority,
            assignee_id=assignee_id,
            due_before=due_before,
            due_after=due_after,
            q=q,
            sort=sort,
        )

    async def list_org_tasks(
        self,
        tenant: TenantPrincipal,
        *,
        limit: int = 25,
        cursor: str | None = None,
        project_id: uuid.UUID | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee_id: uuid.UUID | None = None,
        due_before: datetime | None = None,
        due_after: datetime | None = None,
        q: str | None = None,
        sort: str = "-created_at",
    ) -> TaskListResponse:
        """List tasks across projects in the organization."""
        if sort not in ALLOWED_TASK_SORTS:
            raise ValidationError(
                f"Invalid sort field '{sort}'.",
                details={"field": "sort", "allowed": sorted(ALLOWED_TASK_SORTS)},
            )

        items, next_cursor, has_more = await self._tasks.list_tasks(
            tenant.org_id,
            limit=limit,
            cursor=cursor,
            project_id=project_id,
            assignee_id=assignee_id,
            status=status,
            priority=priority,
            due_before=due_before,
            due_after=due_after,
            query=q.strip() if q else None,
            sort=sort,
        )
        return TaskListResponse(
            data=[TaskResponse.model_validate(t) for t in items],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def get_task(self, task_id: uuid.UUID) -> TaskResponse:
        """Fetch a single task by ID."""
        task = await self._tasks.get_by_id(task_id)
        if task is None:
            raise NotFoundError("Task not found.")
        return TaskResponse.model_validate(task)

    async def update_task(
        self,
        tenant: TenantPrincipal,
        task_id: uuid.UUID,
        payload: UpdateTaskRequest,
    ) -> TaskResponse:
        """Partially update a task in an active project."""
        task = await self._tasks.get_by_id(task_id)
        if task is None:
            raise NotFoundError("Task not found.")
        await self._ensure_project_writable(task.project_id)

        fields_set = payload.model_fields_set
        if "title" in fields_set and payload.title is not None:
            cleaned_title = payload.title.strip()
            if not cleaned_title:
                raise ValidationError("Task title must not be blank.", details={"field": "title"})
            task.title = cleaned_title
        if "description" in fields_set and payload.description is not None:
            task.description = payload.description.strip()
        if "status" in fields_set and payload.status is not None:
            task.status = payload.status
        if "priority" in fields_set and payload.priority is not None:
            task.priority = payload.priority
        if "assignee_id" in fields_set:
            await self._validate_assignee(tenant.org_id, payload.assignee_id)
            task.assignee_id = payload.assignee_id
        if "due_date" in fields_set:
            task.due_date = payload.due_date

        await self._session.flush()
        await self._session.refresh(task)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.updated",
            resource_type="task",
            resource_id=task.id,
            metadata={"status": task.status, "priority": task.priority},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="task.updated",
            data={
                "task_id": str(task.id),
                "project_id": str(task.project_id),
                "title": task.title,
                "status": task.status,
            },
        )
        return TaskResponse.model_validate(task)

    async def delete_task(self, tenant: TenantPrincipal, task_id: uuid.UUID) -> None:
        """Delete a task inside an active project."""
        task = await self._tasks.get_by_id(task_id)
        if task is None:
            raise NotFoundError("Task not found.")
        await self._ensure_project_writable(task.project_id)
        project_id = task.project_id
        title = task.title
        await self._tasks.delete(task)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.deleted",
            resource_type="task",
            resource_id=task_id,
            metadata={"project_id": str(project_id), "title": title},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="task.deleted",
            data={
                "task_id": str(task_id),
                "project_id": str(project_id),
                "title": title,
            },
        )

    async def assign_task(
        self,
        tenant: TenantPrincipal,
        task_id: uuid.UUID,
        payload: AssignTaskRequest,
    ) -> TaskResponse:
        """Assign or unassign a task to an active member of the same organization."""
        task = await self._tasks.get_by_id(task_id)
        if task is None:
            raise NotFoundError("Task not found.")
        await self._ensure_project_writable(task.project_id)
        await self._validate_assignee(tenant.org_id, payload.assignee_id)

        task.assignee_id = payload.assignee_id
        await self._session.flush()
        await self._session.refresh(task)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="task.assigned",
            resource_type="task",
            resource_id=task.id,
            metadata={"assignee_id": str(payload.assignee_id) if payload.assignee_id else None},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="task.updated",
            data={
                "task_id": str(task.id),
                "project_id": str(task.project_id),
                "assignee_id": str(payload.assignee_id) if payload.assignee_id else None,
            },
        )
        return TaskResponse.model_validate(task)
