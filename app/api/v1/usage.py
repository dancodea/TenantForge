from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_redis, require
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.usage import (
    DailyUsageResponse,
    MonthlyUsageResponse,
    OrganizationLimitsResponse,
    UsageByApiKeyResponse,
)
from app.services.usage_service import UsageService

router = APIRouter(prefix="/organizations/{org_id}", tags=["usage"])

_DAILY_USAGE_PARAMS = frozenset({"start_date", "end_date"})


@router.get(
    "/usage",
    response_model=MonthlyUsageResponse,
    summary="Get current month usage totals",
)
async def get_monthly_usage(
    tenant: Annotated[TenantPrincipal, Depends(require("usage:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> MonthlyUsageResponse:
    """Return current billing month usage totals per metric."""
    service = UsageService(db, redis)
    return await service.get_monthly_usage(tenant)


@router.get(
    "/usage/daily",
    response_model=DailyUsageResponse,
    summary="Get daily usage time series",
)
async def get_daily_usage(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("usage:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> DailyUsageResponse:
    """Return daily metric breakdown for a date range."""
    reject_unknown_query_params(request, _DAILY_USAGE_PARAMS)
    service = UsageService(db, redis)
    return await service.get_daily_usage(tenant, start_date=start_date, end_date=end_date)


@router.get(
    "/usage/by-api-key",
    response_model=UsageByApiKeyResponse,
    summary="Get current month usage grouped by API key",
)
async def get_usage_by_api_key(
    tenant: Annotated[TenantPrincipal, Depends(require("usage:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> UsageByApiKeyResponse:
    """Return current month usage metrics grouped per API key."""
    service = UsageService(db, redis)
    return await service.get_usage_by_api_key(tenant)


@router.get(
    "/limits",
    response_model=OrganizationLimitsResponse,
    summary="Get plan limits and live consumption",
)
async def get_organization_limits(
    tenant: Annotated[TenantPrincipal, Depends(require("usage:read", allow_api_key=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> OrganizationLimitsResponse:
    """Return organization plan limits alongside live usage."""
    service = UsageService(db, redis)
    return await service.get_limits(tenant)
