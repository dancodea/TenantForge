import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models.project import Project
from app.repositories.pagination import paginate_keyset


class ProjectRepository:
    """Database access for tenant-scoped projects (protected by RLS)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, project: Project) -> Project:
        """Persist a new project row."""
        self._session.add(project)
        await self._session.flush()
        return project

    async def get_by_id(self, project_id: uuid.UUID) -> Project | None:
        """Fetch a project by ID within active tenant context."""
        stmt = select(Project).where(Project.id == project_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_for_org(self, org_id: uuid.UUID) -> int:
        """Count projects in the organization."""
        stmt = select(func.count(Project.id)).where(Project.org_id == org_id)
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def list_for_org(
        self,
        org_id: uuid.UUID,
        *,
        limit: int,
        cursor: str | None = None,
        status: str | None = None,
        query: str | None = None,
        sort: str = "-created_at",
    ) -> tuple[list[Project], str | None, bool]:
        """List projects with keyset pagination, filtering, and sorting."""
        stmt = select(Project).where(Project.org_id == org_id)
        if status:
            stmt = stmt.where(Project.status == status)
        if query:
            stmt = stmt.where(Project.name.ilike(f"%{query}%"))

        descending = sort.startswith("-")
        sort_field = sort.lstrip("-")
        sort_col: InstrumentedAttribute[Any]
        if sort_field == "name":
            sort_col = Project.name
            is_datetime = False
        else:
            sort_col = Project.created_at
            is_datetime = True

        return await paginate_keyset(
            self._session,
            stmt,
            sort_col=sort_col,
            id_col=Project.id,
            limit=limit,
            cursor=cursor,
            descending=descending,
            is_datetime=is_datetime,
        )

    async def delete(self, project: Project) -> None:
        """Delete a project (cascades to tasks)."""
        await self._session.delete(project)
        await self._session.flush()
