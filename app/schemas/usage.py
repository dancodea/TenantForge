import uuid
from datetime import date

from pydantic import BaseModel


class UsageTotalsSchema(BaseModel):
    """Metric totals for an organization."""

    api_requests: int = 0
    api_errors: int = 0
    projects_created: int = 0
    tasks_created: int = 0


class MonthlyUsageResponse(BaseModel):
    """GET /api/v1/organizations/{org_id}/usage response."""

    period_start: date
    period_end: date
    totals: UsageTotalsSchema


class DailyUsagePoint(BaseModel):
    """Single day usage breakdown."""

    day: date
    api_requests: int = 0
    api_errors: int = 0
    projects_created: int = 0
    tasks_created: int = 0


class DailyUsageResponse(BaseModel):
    """GET /api/v1/organizations/{org_id}/usage/daily response."""

    start_date: date
    end_date: date
    data: list[DailyUsagePoint]


class ApiKeyUsageItem(BaseModel):
    """Usage grouped by API key (or user sessions when api_key_id is None)."""

    api_key_id: uuid.UUID | None
    name: str | None
    prefix: str | None
    totals: UsageTotalsSchema


class UsageByApiKeyResponse(BaseModel):
    """GET /api/v1/organizations/{org_id}/usage/by-api-key response."""

    period_start: date
    period_end: date
    data: list[ApiKeyUsageItem]


class LimitConsumptionItem(BaseModel):
    """Comparison of current consumption against plan limit."""

    limit: int
    current: int
    remaining: int


class OrganizationLimitsResponse(BaseModel):
    """GET /api/v1/organizations/{org_id}/limits response."""

    plan_code: str
    plan_name: str
    members: LimitConsumptionItem
    projects: LimitConsumptionItem
    api_keys: LimitConsumptionItem
    requests_per_minute: int
    requests_per_month: LimitConsumptionItem
    webhook_endpoints: LimitConsumptionItem
    audit_log_retention_days: int
