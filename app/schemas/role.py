import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class PermissionInfoResponse(BaseModel):
    """Permission metadata item."""

    name: str
    description: str


class PermissionListResponse(BaseModel):
    """GET /api/v1/permissions response."""

    data: list[PermissionInfoResponse]


class CreateRoleRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/roles payload."""

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=255)
    permissions: list[str] = Field(min_length=1)


class UpdateRoleRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/roles/{role_id} payload."""

    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    permissions: list[str] | None = Field(default=None, min_length=1)


class RoleResponse(BaseModel):
    """Organization role details with assigned member count."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    description: str
    permissions: list[str]
    is_system: bool
    member_count: int = 0
    created_at: datetime
    updated_at: datetime


class RoleListResponse(BaseModel):
    """GET /api/v1/organizations/{org_id}/roles response."""

    data: list[RoleResponse]
