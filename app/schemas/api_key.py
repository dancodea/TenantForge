import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class CreateApiKeyRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/api-keys payload."""

    name: str = Field(min_length=1, max_length=120)
    scopes: list[str] = Field(min_length=1)
    expires_at: datetime | None = None


class UpdateApiKeyRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/api-keys/{key_id} payload."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    scopes: list[str] | None = Field(default=None, min_length=1)
    expires_at: datetime | None = None


class ApiKeyResponse(BaseModel):
    """Public metadata for an API key (never includes the secret or hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    prefix: str
    scopes: list[str]
    created_by: uuid.UUID | None
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ApiKeyCreatedResponse(ApiKeyResponse):
    """Returned once upon key creation or rotation, containing the plaintext key."""

    key: str


class ApiKeyListResponse(BaseModel):
    """Keyset-paginated list of organization API keys."""

    data: list[ApiKeyResponse]
    next_cursor: str | None
    has_more: bool
