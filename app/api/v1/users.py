import uuid
from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    UserPrincipal,
    get_arq_pool,
    get_current_user_principal,
    get_redis,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.invitation import UserInvitationListResponse
from app.schemas.user import (
    SessionListResponse,
    UpdateProfileRequest,
    UserOrganizationListResponse,
    UserProfileResponse,
)
from app.services.invitation_service import InvitationService
from app.services.user_service import UserService

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/me",
    response_model=UserProfileResponse,
    summary="Get current user profile",
)
async def get_me(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
) -> UserProfileResponse:
    """Return the authenticated user's profile and verification status."""
    return UserService.to_profile_response(principal.user)


@router.patch(
    "/me",
    response_model=UserProfileResponse,
    summary="Update current user profile",
)
async def update_me(
    payload: UpdateProfileRequest,
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserProfileResponse:
    """Update current user's full name or email (email change clears verification)."""
    service = UserService(db, redis, settings, arq_pool)
    return await service.update_profile(principal.user, payload)


@router.get(
    "/me/sessions",
    response_model=SessionListResponse,
    summary="List active sessions",
)
async def list_my_sessions(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SessionListResponse:
    """List active sessions for the current user."""
    service = UserService(db, redis, settings)
    return await service.list_sessions(principal.user, principal.session_id)


@router.delete(
    "/me/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an active session",
)
async def revoke_my_session(
    session_id: uuid.UUID,
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Revoke one active session belonging to the current user."""
    service = UserService(db, redis, settings)
    await service.revoke_session(principal.user, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/me/organizations",
    response_model=UserOrganizationListResponse,
    summary="List organizations the current user belongs to",
)
async def list_my_organizations(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserOrganizationListResponse:
    """Return organizations the authenticated user belongs to with their role in each."""
    service = UserService(db, redis, settings)
    return await service.list_organizations(principal.user)


@router.get(
    "/me/invitations",
    response_model=UserInvitationListResponse,
    summary="List pending invitations for the current user",
)
async def list_my_invitations(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserInvitationListResponse:
    """Return pending invitations addressed to the authenticated user's email."""
    service = InvitationService(db, redis, settings)
    return await service.list_user_invitations(principal.user)


@router.delete(
    "/me",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete current user account",
)
async def delete_me(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Soft-delete and anonymize account (blocked with 409 if owning any organization)."""
    service = UserService(db, redis, settings)
    await service.delete_account(principal.user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
