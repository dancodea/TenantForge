from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_arq_pool, get_redis, require
from app.db.session import get_tenant_db
from app.schemas.billing import ChangeSubscriptionRequest, SubscriptionResponse
from app.services.billing_service import BillingService

router = APIRouter(prefix="/organizations/{org_id}/subscription", tags=["billing"])


@router.get(
    "",
    response_model=SubscriptionResponse,
    summary="Get active subscription",
)
async def get_subscription(
    tenant: Annotated[TenantPrincipal, Depends(require("billing:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> SubscriptionResponse:
    """Return the organization's current subscription details."""
    service = BillingService(db, redis)
    return await service.get_subscription(tenant)


@router.put(
    "",
    response_model=SubscriptionResponse,
    summary="Change subscription plan",
)
async def change_subscription(
    payload: ChangeSubscriptionRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("billing:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
) -> SubscriptionResponse:
    """Upgrade immediately or downgrade after validating current usage limits."""
    service = BillingService(db, redis, arq_pool)
    return await service.change_subscription(tenant, payload)


@router.post(
    "/cancel",
    response_model=SubscriptionResponse,
    summary="Cancel subscription at period end",
)
async def cancel_subscription(
    tenant: Annotated[TenantPrincipal, Depends(require("billing:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> SubscriptionResponse:
    """Schedule paid subscription to revert to Free at the end of the current period."""
    service = BillingService(db, redis)
    return await service.cancel_subscription(tenant)


@router.post(
    "/resume",
    response_model=SubscriptionResponse,
    summary="Resume subscription scheduled for cancellation",
)
async def resume_subscription(
    tenant: Annotated[TenantPrincipal, Depends(require("billing:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> SubscriptionResponse:
    """Clear a pending cancellation before period end."""
    service = BillingService(db, redis)
    return await service.resume_subscription(tenant)
