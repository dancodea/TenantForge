from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    TenantPrincipal,
    UserPrincipal,
    get_arq_pool,
    get_redis,
    require,
    require_verified_user,
)
from app.db.session import get_db, get_tenant_db
from app.schemas.member import TransferOwnershipRequest
from app.schemas.organization import (
    CreateOrganizationRequest,
    DeleteOrganizationRequest,
    OrganizationResponse,
    OrganizationSettingsSchema,
    UpdateOrganizationRequest,
    UpdateOrganizationSettingsRequest,
)
from app.services.member_service import MemberService
from app.services.organization_service import OrganizationService

router = APIRouter(prefix="/organizations", tags=["organizations"])


@router.post(
    "",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organization",
)
async def create_organization(
    payload: CreateOrganizationRequest,
    principal: Annotated[UserPrincipal, Depends(require_verified_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> OrganizationResponse:
    """Create an organization, seed system roles and free subscription, make caller owner."""
    service = OrganizationService(db, redis)
    return await service.create_organization(principal.user, payload)


@router.get(
    "/{org_id}",
    response_model=OrganizationResponse,
    summary="Get organization details",
)
async def get_organization(
    tenant: Annotated[TenantPrincipal, Depends(require("org:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> OrganizationResponse:
    """Return organization details and current subscription plan."""
    service = OrganizationService(db, redis)
    return await service.get_organization(tenant)


@router.patch(
    "/{org_id}",
    response_model=OrganizationResponse,
    summary="Update organization",
)
async def update_organization(
    payload: UpdateOrganizationRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("org:update"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> OrganizationResponse:
    """Rename organization or change its unique slug."""
    service = OrganizationService(db, redis)
    return await service.update_organization(tenant, payload)


@router.delete(
    "/{org_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete organization",
)
async def delete_organization(
    payload: DeleteOrganizationRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("org:delete"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> Response:
    """Soft-delete organization after confirming its slug."""
    service = OrganizationService(db, redis)
    await service.delete_organization(tenant, payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{org_id}/settings",
    response_model=OrganizationSettingsSchema,
    summary="Get organization settings",
)
async def get_organization_settings(
    tenant: Annotated[TenantPrincipal, Depends(require("org:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> OrganizationSettingsSchema:
    """Read organization settings JSON."""
    service = OrganizationService(db, redis)
    return await service.get_settings(tenant)


@router.patch(
    "/{org_id}/settings",
    response_model=OrganizationSettingsSchema,
    summary="Update organization settings",
)
async def update_organization_settings(
    payload: UpdateOrganizationSettingsRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("org:update"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> OrganizationSettingsSchema:
    """Validate and update organization settings JSON."""
    service = OrganizationService(db, redis)
    return await service.update_settings(tenant, payload)


@router.post(
    "/{org_id}/leave",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Leave organization",
)
async def leave_organization(
    tenant: Annotated[TenantPrincipal, Depends(require("org:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> Response:
    """Allow the caller to leave the organization (owner must transfer first)."""
    service = MemberService(db, redis)
    await service.leave_organization(tenant)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{org_id}/transfer-ownership",
    response_model=OrganizationResponse,
    summary="Transfer organization ownership",
)
async def transfer_ownership(
    payload: TransferOwnershipRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("org:transfer"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
) -> OrganizationResponse:
    """Transfer organization ownership to another active member (requires password)."""
    service = MemberService(db, redis, arq_pool)
    return await service.transfer_ownership(tenant, payload)
