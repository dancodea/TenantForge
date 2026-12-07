import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    TenantPrincipal,
    UserPrincipal,
    get_current_user_principal,
    get_redis,
    require,
)
from app.db.session import get_tenant_db
from app.schemas.role import (
    CreateRoleRequest,
    PermissionListResponse,
    RoleListResponse,
    RoleResponse,
    UpdateRoleRequest,
)
from app.services.role_service import RoleService

router = APIRouter(tags=["roles-and-permissions"])


@router.get(
    "/permissions",
    response_model=PermissionListResponse,
    summary="List all platform permissions",
)
async def list_permissions(
    _principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
) -> PermissionListResponse:
    """Return the fixed catalogue of permissions with descriptions."""
    return RoleService.list_permissions()


@router.get(
    "/organizations/{org_id}/roles",
    response_model=RoleListResponse,
    summary="List organization roles",
)
async def list_roles(
    tenant: Annotated[TenantPrincipal, Depends(require("roles:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> RoleListResponse:
    """List system and custom roles in the organization with member counts."""
    service = RoleService(db, redis)
    return await service.list_roles(tenant)


@router.post(
    "/organizations/{org_id}/roles",
    response_model=RoleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a custom role",
)
async def create_role(
    payload: CreateRoleRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("roles:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> RoleResponse:
    """Create a custom role enforcing anti-escalation rules."""
    service = RoleService(db, redis)
    return await service.create_role(tenant, payload)


@router.get(
    "/organizations/{org_id}/roles/{role_id}",
    response_model=RoleResponse,
    summary="Get one role",
)
async def get_role(
    role_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("roles:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> RoleResponse:
    """Return details of one organization role."""
    service = RoleService(db, redis)
    return await service.get_role(tenant, role_id)


@router.patch(
    "/organizations/{org_id}/roles/{role_id}",
    response_model=RoleResponse,
    summary="Update a custom role",
)
async def update_role(
    role_id: uuid.UUID,
    payload: UpdateRoleRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("roles:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> RoleResponse:
    """Edit a custom role and invalidate cached permissions."""
    service = RoleService(db, redis)
    return await service.update_role(tenant, role_id, payload)


@router.delete(
    "/organizations/{org_id}/roles/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a custom role",
)
async def delete_role(
    role_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("roles:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> Response:
    """Delete an unused custom role."""
    service = RoleService(db, redis)
    await service.delete_role(tenant, role_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
