import uuid

from pydantic import BaseModel, ConfigDict


class PlanLimitsSchema(BaseModel):
    """Typed plan limits matching section 6.1."""

    model_config = ConfigDict(from_attributes=True)

    members: int
    projects: int
    api_keys: int
    requests_per_minute: int
    requests_per_month: int
    webhook_endpoints: int
    audit_log_retention_days: int


class PlanResponse(BaseModel):
    """Public plan response schema."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    price_cents: int
    limits: PlanLimitsSchema


class PlanListResponse(BaseModel):
    """Response envelope for GET /api/v1/plans."""

    data: list[PlanResponse]
