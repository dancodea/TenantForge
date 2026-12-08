import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.errors import ConflictError, InternalError, NotFoundError, ValidationError
from app.core.usage_metering import record_usage_metric
from app.models.project import Project
from app.repositories.plan_repository import PlanRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.task_repository import TaskRepository
from app.schemas.project import (
    CreateProjectRequest,
    ProjectDetailResponse,
    ProjectListResponse,
    ProjectResponse,
    ProjectTaskCounts,
    UpdateProjectRequest,
)
from app.services.audit_service import actor_from_tenant, record_audit_event, record_outbox_event
from app.services.plan_limits import enforce_plan_count_limit

ALLOWED_PROJECT_SORTS = frozenset({"-created_at", "created_at", "name", "-name"})


class ProjectService:
    """Business logic for organization projects."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self._session = session
        self._redis = redis
        self._projects = ProjectRepository(session)
        self._tasks = TaskRepository(session)
        self._plans = PlanRepository(session)

    async def create_project(
        self,
        tenant: TenantPrincipal,
        payload: CreateProjectRequest,
    ) -> ProjectResponse:
        """Create a project after checking the organization's plan project limit."""
        name = payload.name.strip()
        if not name:
            raise ValidationError("Project name must not be blank.", details={"field": "name"})

        plan = await self._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")

        current_projects = await self._projects.count_for_org(tenant.org_id)
        enforce_plan_count_limit(
            plan,
            limit_key="projects",
            current_count=current_projects,
            resource_label="projects",
        )

        project = Project(
            org_id=tenant.org_id,
            name=name,
            description=payload.description.strip(),
            status="active",
            created_by=tenant.user_id,
        )
        await self._projects.create(project)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="project.created",
            resource_type="project",
            resource_id=project.id,
            metadata={"name": project.name},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="project.created",
            data={
                "project_id": str(project.id),
                "name": project.name,
                "status": project.status,
            },
        )
        if self._redis is not None:
            await record_usage_metric(
                self._redis,
                org_id=tenant.org_id,
                metric="projects_created",
                api_key_id=tenant.api_key_id,
            )
        return ProjectResponse.model_validate(project)

    async def list_projects(
        self,
        tenant: TenantPrincipal,
        *,
        limit: int = 25,
        cursor: str | None = None,
        status: str | None = None,
        q: str | None = None,
        sort: str = "-created_at",
    ) -> ProjectListResponse:
        """List projects in the organization with keyset pagination, filter, and sort."""
        if sort not in ALLOWED_PROJECT_SORTS:
            raise ValidationError(
                f"Invalid sort field '{sort}'.",
                details={"field": "sort", "allowed": sorted(ALLOWED_PROJECT_SORTS)},
            )

        items, next_cursor, has_more = await self._projects.list_for_org(
            tenant.org_id,
            limit=limit,
            cursor=cursor,
            status=status,
            query=q.strip() if q else None,
            sort=sort,
        )
        return ProjectListResponse(
            data=[ProjectResponse.model_validate(p) for p in items],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def get_project(
        self,
        tenant: TenantPrincipal,
        project_id: uuid.UUID,
    ) -> ProjectDetailResponse:
        """Fetch one project with its task counts."""
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")

        counts = await self._tasks.count_by_status_for_project(tenant.org_id, project.id)
        base = ProjectResponse.model_validate(project)
        return ProjectDetailResponse(
            **base.model_dump(),
            task_counts=ProjectTaskCounts(**counts),
        )

    async def update_project(
        self,
        tenant: TenantPrincipal,
        project_id: uuid.UUID,
        payload: UpdateProjectRequest,
    ) -> ProjectResponse:
        """Partially update an active project."""
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")
        if project.status == "archived":
            raise ConflictError("Archived projects cannot be modified. Restore the project first.")

        if payload.name is not None:
            cleaned_name = payload.name.strip()
            if not cleaned_name:
                raise ValidationError("Project name must not be blank.", details={"field": "name"})
            project.name = cleaned_name

        if payload.description is not None:
            project.description = payload.description.strip()

        await self._session.flush()
        await self._session.refresh(project)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="project.updated",
            resource_type="project",
            resource_id=project.id,
            metadata={"name": project.name},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="project.updated",
            data={
                "project_id": str(project.id),
                "name": project.name,
                "status": project.status,
            },
        )
        return ProjectResponse.model_validate(project)

    async def delete_project(self, tenant: TenantPrincipal, project_id: uuid.UUID) -> None:
        """Delete a project and cascade-delete all its tasks."""
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")
        project_name = project.name
        await self._projects.delete(project)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="project.deleted",
            resource_type="project",
            resource_id=project_id,
            metadata={"name": project_name},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="project.deleted",
            data={"project_id": str(project_id), "name": project_name},
        )

    async def archive_project(
        self,
        tenant: TenantPrincipal,
        project_id: uuid.UUID,
    ) -> ProjectResponse:
        """Archive a project so its tasks become read-only."""
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")
        if project.status == "archived":
            raise ConflictError("Project is already archived.")

        project.status = "archived"
        project.archived_at = datetime.now(UTC)
        await self._session.flush()
        await self._session.refresh(project)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="project.archived",
            resource_type="project",
            resource_id=project.id,
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="project.updated",
            data={
                "project_id": str(project.id),
                "name": project.name,
                "status": project.status,
            },
        )
        return ProjectResponse.model_validate(project)

    async def restore_project(
        self,
        tenant: TenantPrincipal,
        project_id: uuid.UUID,
    ) -> ProjectResponse:
        """Restore an archived project back to active status."""
        project = await self._projects.get_by_id(project_id)
        if project is None:
            raise NotFoundError("Project not found.")
        if project.status != "archived":
            raise ConflictError("Project is not archived.")

        project.status = "active"
        project.archived_at = None
        await self._session.flush()
        await self._session.refresh(project)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="project.restored",
            resource_type="project",
            resource_id=project.id,
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="project.updated",
            data={
                "project_id": str(project.id),
                "name": project.name,
                "status": project.status,
            },
        )
        return ProjectResponse.model_validate(project)
