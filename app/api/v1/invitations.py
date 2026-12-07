import uuid
from typing import Annotated, Literal

from arq import ArqRedis
from fastapi import APIRouter, Depends, Query, Request, Response, status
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
from app.core.config import Settings, get_settings
from app.db.session import get_db, get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.invitation import (
    AcceptInvitationResponse,
    CreateInvitationRequest,
    InvitationListResponse,
    InvitationPreviewResponse,
    InvitationResponse,
)
from app.services.invitation_service import InvitationService

router = APIRouter(tags=["invitations"])

_LIST_INVITATIONS_PARAMS = frozenset({"limit", "cursor", "status"})


@router.post(
    "/organizations/{org_id}/invitations",
    response_model=InvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create organization invitation",
)
async def create_invitation(
    payload: CreateInvitationRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("members:invite"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvitationResponse:
    """Create an invitation and queue the invitation email."""
    service = InvitationService(db, redis, settings, arq_pool)
    return await service.create_invitation(tenant, payload)


@router.get(
    "/organizations/{org_id}/invitations",
    response_model=InvitationListResponse,
    summary="List organization invitations",
)
async def list_invitations(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("members:invite"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    status_filter: Annotated[
        Literal["pending", "accepted", "revoked", "expired"] | None,
        Query(alias="status"),
    ] = None,
) -> InvitationListResponse:
    """List pending and past invitations for the organization."""
    reject_unknown_query_params(request, _LIST_INVITATIONS_PARAMS)
    service = InvitationService(db, redis, settings)
    return await service.list_invitations(
        tenant,
        limit=limit,
        cursor=cursor,
        status_filter=status_filter,
    )


@router.delete(
    "/organizations/{org_id}/invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke organization invitation",
)
async def revoke_invitation(
    invitation_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("members:invite"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Revoke a pending organization invitation."""
    service = InvitationService(db, redis, settings)
    await service.revoke_invitation(tenant, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/organizations/{org_id}/invitations/{invitation_id}/resend",
    response_model=InvitationResponse,
    summary="Resend organization invitation",
)
async def resend_invitation(
    invitation_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("members:invite"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvitationResponse:
    """Issue a fresh invitation token and re-send the invitation email."""
    service = InvitationService(db, redis, settings, arq_pool)
    return await service.resend_invitation(tenant, invitation_id)


@router.get(
    "/invitations/{token}",
    response_model=InvitationPreviewResponse,
    summary="Preview an invitation",
)
async def preview_invitation(
    token: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvitationPreviewResponse:
    """Show organization name and role for a valid invitation token."""
    service = InvitationService(db, redis, settings)
    return await service.preview_invitation(token)


@router.post(
    "/invitations/{token}/accept",
    response_model=AcceptInvitationResponse,
    summary="Accept an invitation",
)
async def accept_invitation(
    token: str,
    principal: Annotated[UserPrincipal, Depends(require_verified_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AcceptInvitationResponse:
    """Accept an invitation as a verified user matching the invited email."""
    service = InvitationService(db, redis, settings)
    return await service.accept_invitation(principal.user, token)
