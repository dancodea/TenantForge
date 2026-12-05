import re
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DOMAIN_PATTERN = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")


class OrganizationSettingsSchema(BaseModel):
    """Organization settings JSONB payload."""

    default_role: str = "member"
    allowed_email_domains: list[str] = Field(default_factory=list)
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {value}") from exc
        return value

    @field_validator("allowed_email_domains")
    @classmethod
    def validate_domains(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for raw in values:
            domain = raw.strip().lower()
            if not DOMAIN_PATTERN.match(domain):
                raise ValueError(f"Invalid domain format: {raw}")
            if domain not in normalized:
                normalized.append(domain)
        return normalized


class UpdateOrganizationSettingsRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/settings payload."""

    default_role: str | None = Field(default=None, min_length=1, max_length=64)
    allowed_email_domains: list[str] | None = None
    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {value}") from exc
        return value

    @field_validator("allowed_email_domains")
    @classmethod
    def validate_domains(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        normalized: list[str] = []
        for raw in values:
            domain = raw.strip().lower()
            if not DOMAIN_PATTERN.match(domain):
                raise ValueError(f"Invalid domain format: {raw}")
            if domain not in normalized:
                normalized.append(domain)
        return normalized


class CreateOrganizationRequest(BaseModel):
    """POST /api/v1/organizations payload."""

    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=80)


class UpdateOrganizationRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id} payload."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=80)


class DeleteOrganizationRequest(BaseModel):
    """DELETE /api/v1/organizations/{org_id} confirmation payload."""

    slug: str = Field(min_length=1, max_length=80)


class OrganizationPlanSummary(BaseModel):
    """Plan summary embedded in organization responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    price_cents: int


class OrganizationResponse(BaseModel):
    """Organization details response."""

    id: uuid.UUID
    name: str
    slug: str
    status: str
    owner_id: uuid.UUID
    plan: OrganizationPlanSummary
    settings: OrganizationSettingsSchema
    role: str | None = None
    created_at: datetime
    updated_at: datetime
