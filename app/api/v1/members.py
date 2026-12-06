import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_redis, require
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.member import MemberListResponse, MemberResponse, UpdateMemberRoleRequest
from app.services.member_service import MemberService

router = APIRouter(prefix="/organizations/{org_id}/members", tags=["members"])

_LIST_MEMBERS_PARAMS = frozenset({"limit", "cursor", "q", "role", "role_id"})


@router.get(
    "",
    response_model=MemberListResponse,
    summary="List organization members",
)
async def list_members(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("members:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    q: str | None = None,
    role: str | None = None,
    role_id: uuid.UUID | None = None,
) -> MemberListResponse:
    """List organization members with keyset pagination, search, and role filtering."""
    reject_unknown_query_params(request, _LIST_MEMBERS_PARAMS)
    service = MemberService(db, redis)
    return await service.list_members(
        tenant,
        limit=limit,
        cursor=cursor,
        q=q,
        role_name=role,
        role_id=role_id,
    )


@router.get(
    "/{user_id}",
    response_model=MemberResponse,
    summary="Get organization member",
)
async def get_member(
    user_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("members:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> MemberResponse:
    """Return one organization member with role and join date."""
    service = MemberService(db, redis)
    return await service.get_member(tenant, user_id)


@router.patch(
    "/{user_id}",
    response_model=MemberResponse,
    summary="Update member role",
)
async def update_member_role(
    user_id: uuid.UUID,
    payload: UpdateMemberRoleRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("members:update"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> MemberResponse:
    """Change a member's role enforcing anti-escalation and single-owner rules."""
    service = MemberService(db, redis)
    return await service.update_member_role(tenant, user_id, payload)


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove organization member",
)
async def remove_member(
    user_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("members:remove"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> Response:
    """Remove a member from the organization (cannot remove owner)."""
    service = MemberService(db, redis)
    await service.remove_member(tenant, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
