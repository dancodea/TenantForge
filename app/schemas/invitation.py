import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr


class CreateInvitationRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/invitations payload."""

    email: EmailStr
    role_id: uuid.UUID | None = None


class InvitationResponse(BaseModel):
    """Organization invitation details."""

    id: uuid.UUID
    org_id: uuid.UUID
    email: EmailStr
    role_id: uuid.UUID | None
    role_name: str
    invited_by: uuid.UUID | None
    status: str
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class InvitationListResponse(BaseModel):
    """Keyset-paginated list of organization invitations."""

    data: list[InvitationResponse]
    next_cursor: str | None
    has_more: bool


class InvitationPreviewResponse(BaseModel):
    """Public preview returned by GET /api/v1/invitations/{token}."""

    org_id: uuid.UUID
    org_name: str
    org_slug: str
    email: EmailStr
    role_name: str
    expires_at: datetime


class AcceptInvitationResponse(BaseModel):
    """Membership summary returned by POST /api/v1/invitations/{token}/accept."""

    org_id: uuid.UUID
    org_name: str
    org_slug: str
    role_id: uuid.UUID
    role_name: str
    joined_at: datetime


class UserInvitationResponse(BaseModel):
    """Pending invitation summary for GET /api/v1/users/me/invitations."""

    id: uuid.UUID
    org_id: uuid.UUID
    org_name: str
    org_slug: str
    email: EmailStr
    role_id: uuid.UUID | None
    role_name: str
    expires_at: datetime
    created_at: datetime


class UserInvitationListResponse(BaseModel):
    """GET /api/v1/users/me/invitations response."""

    data: list[UserInvitationResponse]
