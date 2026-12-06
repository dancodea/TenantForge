import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TaskStatus = Literal["todo", "in_progress", "done"]
TaskPriority = Literal["low", "medium", "high", "urgent"]


class CreateTaskRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/projects/{project_id}/tasks payload."""

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    status: TaskStatus = "todo"
    priority: TaskPriority = "medium"
    assignee_id: uuid.UUID | None = None
    due_date: datetime | None = None


class UpdateTaskRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/tasks/{task_id} payload."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    assignee_id: uuid.UUID | None = None
    due_date: datetime | None = None


class AssignTaskRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/tasks/{task_id}/assign payload."""

    assignee_id: uuid.UUID | None = None


class TaskResponse(BaseModel):
    """Task response schema."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    title: str
    description: str
    status: str
    priority: str
    assignee_id: uuid.UUID | None
    due_date: datetime | None
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class TaskListResponse(BaseModel):
    """Keyset-paginated list of tasks."""

    data: list[TaskResponse]
    next_cursor: str | None
    has_more: bool
