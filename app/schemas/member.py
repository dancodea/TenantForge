import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class MemberResponse(BaseModel):
    """Organization member summary."""

    user_id: uuid.UUID
    email: EmailStr
    full_name: str
    role_id: uuid.UUID
    role_name: str
    status: str
    joined_at: datetime


class MemberListResponse(BaseModel):
    """Keyset-paginated list of organization members."""

    data: list[MemberResponse]
    next_cursor: str | None
    has_more: bool


class UpdateMemberRoleRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/members/{user_id} payload."""

    role_id: uuid.UUID


class TransferOwnershipRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/transfer-ownership payload."""

    new_owner_id: uuid.UUID
    password: str = Field(min_length=1, max_length=128)
