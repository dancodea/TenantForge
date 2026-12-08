from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    UserPrincipal,
    get_arq_pool,
    get_current_user_principal,
    get_redis,
)
from app.core.config import Settings, get_settings
from app.core.rate_limit import enforce_auth_rate_limit
from app.db.session import get_db
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
    TokenPairResponse,
    VerifyEmailRequest,
)
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str | None:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.client.host if request.client else None


async def rate_limit_auth(
    request: Request,
    redis: Annotated[Redis, Depends(get_redis)],
) -> None:
    """Enforce strict fail-closed IP rate limiting on public authentication routes."""
    await enforce_auth_rate_limit(request, redis)


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_auth)],
    summary="Register a new user account",
)
async def register(
    payload: RegisterRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RegisterResponse:
    """Create a user account and queue an email verification message."""
    service = AuthService(db, redis, settings, arq_pool)
    return await service.register(payload)


@router.post(
    "/login",
    response_model=TokenPairResponse,
    dependencies=[Depends(rate_limit_auth)],
    summary="Log in with email and password",
)
async def login(
    payload: LoginRequest,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenPairResponse:
    """Authenticate user credentials and return access and refresh tokens."""
    service = AuthService(db, redis, settings)
    return await service.login(
        payload,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )


@router.post(
    "/refresh",
    response_model=TokenPairResponse,
    dependencies=[Depends(rate_limit_auth)],
    summary="Rotate a refresh token",
)
async def refresh_token(
    payload: RefreshRequest,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenPairResponse:
    """Rotate refresh token and revoke the session family if reuse is detected."""
    service = AuthService(db, redis, settings)
    return await service.refresh(
        payload,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out of the current session",
)
async def logout(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Revoke the current session family and denylist the access token sid."""
    service = AuthService(db, redis, settings)
    await service.logout(session_id=principal.session_id, user_id=principal.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/logout-all",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out of all sessions",
)
async def logout_all(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Revoke every active session of the authenticated user."""
    service = AuthService(db, redis, settings)
    await service.logout_all(user_id=principal.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/verify-email",
    response_model=MessageResponse,
    dependencies=[Depends(rate_limit_auth)],
    summary="Verify email address",
)
async def verify_email(
    payload: VerifyEmailRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    """Consume a single-use email verification token."""
    service = AuthService(db, redis, settings, arq_pool)
    return await service.verify_email(payload)


@router.post(
    "/resend-verification",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_auth)],
    summary="Resend email verification",
)
async def resend_verification(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    """Queue a fresh email verification message (rate limited)."""
    service = AuthService(db, redis, settings, arq_pool)
    return await service.resend_verification(principal.user)


@router.post(
    "/forgot-password",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_auth)],
    summary="Request password reset email",
)
async def forgot_password(
    payload: ForgotPasswordRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    """Always return 202 and queue a reset email if the account exists."""
    service = AuthService(db, redis, settings, arq_pool)
    return await service.forgot_password(payload)


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    dependencies=[Depends(rate_limit_auth)],
    summary="Reset password with token",
)
async def reset_password(
    payload: ResetPasswordRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    """Set a new password using a reset token and revoke all active sessions."""
    service = AuthService(db, redis, settings, arq_pool)
    return await service.reset_password(payload)


@router.post(
    "/change-password",
    response_model=MessageResponse,
    summary="Change current password",
)
async def change_password(
    payload: ChangePasswordRequest,
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MessageResponse:
    """Change password using current password and revoke all other sessions."""
    service = AuthService(db, redis, settings, arq_pool)
    return await service.change_password(principal.user, principal.session_id, payload)
