import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.task import Task
from app.repositories.pagination import paginate_keyset


class TaskRepository:
    """Database access for tenant-scoped tasks (protected by RLS)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, task: Task) -> Task:
        """Persist a new task row."""
        self._session.add(task)
        await self._session.flush()
        return task

    async def get_by_id(self, task_id: uuid.UUID) -> Task | None:
        """Fetch a task by ID within active tenant context."""
        stmt = select(Task).where(Task.id == task_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_by_status_for_project(
        self,
        org_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> dict[str, int]:
        """Return task counts grouped by status for a project."""
        stmt = (
            select(Task.status, func.count(Task.id))
            .where(Task.org_id == org_id, Task.project_id == project_id)
            .group_by(Task.status)
        )
        rows = (await self._session.execute(stmt)).all()
        counts = {"todo": 0, "in_progress": 0, "done": 0}
        total = 0
        for status_val, count in rows:
            cnt = int(count)
            counts[str(status_val)] = cnt
            total += cnt
        counts["total"] = total
        return counts

    async def list_tasks(
        self,
        org_id: uuid.UUID,
        *,
        limit: int,
        cursor: str | None = None,
        project_id: uuid.UUID | None = None,
        assignee_id: uuid.UUID | None = None,
        status: str | None = None,
        priority: str | None = None,
        due_before: datetime | None = None,
        due_after: datetime | None = None,
        query: str | None = None,
        sort: str = "-created_at",
    ) -> tuple[list[Task], str | None, bool]:
        """List tasks with keyset pagination and filtering."""
        stmt = select(Task).where(Task.org_id == org_id)

        if project_id is not None:
            stmt = stmt.where(Task.project_id == project_id)
        if assignee_id is not None:
            stmt = stmt.where(Task.assignee_id == assignee_id)
        if status:
            stmt = stmt.where(Task.status == status)
        if priority:
            stmt = stmt.where(Task.priority == priority)
        if due_before is not None:
            stmt = stmt.where(Task.due_date.is_not(None), Task.due_date <= due_before)
        if due_after is not None:
            stmt = stmt.where(Task.due_date.is_not(None), Task.due_date >= due_after)
        if query:
            stmt = stmt.where(Task.title.ilike(f"%{query}%"))

        descending = sort.startswith("-")
        return await paginate_keyset(
            self._session,
            stmt,
            sort_col=Task.created_at,
            id_col=Task.id,
            limit=limit,
            cursor=cursor,
            descending=descending,
            is_datetime=True,
        )

    async def delete(self, task: Task) -> None:
        """Delete a task."""
        await self._session.delete(task)
        await self._session.flush()
