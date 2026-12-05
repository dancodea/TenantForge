import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class UserProfileResponse(BaseModel):
    """GET/PATCH /api/v1/users/me response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    email_verified: bool
    email_verified_at: datetime | None
    mfa_enabled: bool
    is_platform_admin: bool
    status: str
    last_login_at: datetime | None
    created_at: datetime


class UpdateProfileRequest(BaseModel):
    """PATCH /api/v1/users/me payload."""

    full_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: EmailStr | None = None


class SessionResponse(BaseModel):
    """Active user session summary."""

    session_id: uuid.UUID
    user_agent: str | None
    ip_address: str | None
    last_used_at: datetime | None
    created_at: datetime
    expires_at: datetime
    is_current: bool


class SessionListResponse(BaseModel):
    """GET /api/v1/users/me/sessions response."""

    data: list[SessionResponse]


class UserOrganizationResponse(BaseModel):
    """Organization membership summary for GET /api/v1/users/me/organizations."""

    org_id: uuid.UUID
    name: str
    slug: str
    status: str
    plan_code: str
    plan_name: str
    role_id: uuid.UUID
    role_name: str
    joined_at: datetime


class UserOrganizationListResponse(BaseModel):
    """GET /api/v1/users/me/organizations response."""

    data: list[UserOrganizationResponse]
