import uuid
from dataclasses import dataclass
from typing import Annotated, Literal

import structlog
from arq import ArqRedis
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.auth_service import sid_denylist_key

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    """Authenticated caller context (user session or API key)."""

    kind: Literal["user", "api_key"]
    user_id: uuid.UUID
    session_id: uuid.UUID
    is_platform_admin: bool
    user: User


def get_redis(request: Request) -> Redis:
    """Return the shared async Redis client from app state."""
    client: Redis = request.app.state.redis
    return client


def get_arq_pool(request: Request) -> ArqRedis:
    """Return the shared ARQ Redis pool from app state."""
    pool: ArqRedis = request.app.state.arq_pool
    return pool


async def get_current_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    """Validate Bearer JWT, check Redis sid denylist, and load active User."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError(
            "Missing authentication credentials.",
            code="unauthenticated",
        )

    claims = decode_access_token(credentials.credentials, settings)

    if await redis.exists(sid_denylist_key(claims.session_id)):
        raise AuthenticationError(
            "Session has been revoked.",
            code="unauthenticated",
        )

    user = await UserRepository(db).get_by_id(claims.user_id)
    if user is None or user.status != "active":
        raise AuthenticationError(
            "Authentication credentials are invalid.",
            code="unauthenticated",
        )

    structlog.contextvars.bind_contextvars(principal_id=str(user.id))
    return Principal(
        kind="user",
        user_id=user.id,
        session_id=claims.session_id,
        is_platform_admin=user.is_platform_admin,
        user=user,
    )


async def get_current_user(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> User:
    """Return the authenticated User ORM model for user-only endpoints."""
    return principal.user
