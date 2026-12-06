import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class CreateProjectRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/projects payload."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=5000)


class UpdateProjectRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/projects/{project_id} payload."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=5000)


class ProjectTaskCounts(BaseModel):
    """Task status counts returned with project details."""

    total: int = 0
    todo: int = 0
    in_progress: int = 0
    done: int = 0


class ProjectResponse(BaseModel):
    """Project summary response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    description: str
    status: str
    created_by: uuid.UUID | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ProjectDetailResponse(ProjectResponse):
    """Project detail response including task counts."""

    task_counts: ProjectTaskCounts


class ProjectListResponse(BaseModel):
    """Keyset-paginated list of projects."""

    data: list[ProjectResponse]
    next_cursor: str | None
    has_more: bool
