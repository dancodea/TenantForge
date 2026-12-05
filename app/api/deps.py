import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Literal

import structlog
from arq import ArqRedis
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError, NotFoundError, PermissionDeniedError
from app.core.security import decode_access_token
from app.db.session import get_db, get_tenant_db
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.user import User
from app.repositories.membership_repository import MembershipRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.role_repository import RoleRepository
from app.repositories.user_repository import UserRepository
from app.services.auth_service import sid_denylist_key

bearer_scheme = HTTPBearer(auto_error=False)
RBAC_CACHE_TTL_SECONDS = 60


def rbac_cache_key(org_id: uuid.UUID, membership_id: uuid.UUID) -> str:
    """Return Redis cache key for a membership's resolved permissions."""
    return f"rbac:perms:{org_id}:{membership_id}"


async def invalidate_org_permission_cache(redis: Redis, org_id: uuid.UUID) -> None:
    """Drop all cached membership permissions for an organization."""
    pattern = f"rbac:perms:{org_id}:*"
    keys = [key async for key in redis.scan_iter(match=pattern)]
    if keys:
        await redis.delete(*keys)


@dataclass(frozen=True)
class Principal:
    """Authenticated caller context (user session or API key)."""

    kind: Literal["user", "api_key"]
    user_id: uuid.UUID
    session_id: uuid.UUID
    is_platform_admin: bool
    user: User


@dataclass(frozen=True)
class TenantPrincipal:
    """Authenticated caller resolved against a specific tenant organization."""

    kind: Literal["user", "api_key"]
    user_id: uuid.UUID
    session_id: uuid.UUID | None
    is_platform_admin: bool
    user: User | None
    org_id: uuid.UUID
    organization: Organization
    membership: Membership | None
    role_name: str
    permissions: frozenset[str]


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


async def require_verified_user(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> Principal:
    """Ensure the authenticated user has verified their email address."""
    if principal.user.email_verified_at is None:
        raise PermissionDeniedError(
            "Please verify your email address before performing this action.",
            code="email_not_verified",
        )
    return principal


async def resolve_membership(
    org_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> TenantPrincipal:
    """Resolve organization membership under RLS and load cached RBAC permissions."""
    org = await OrganizationRepository(db).get_by_id(org_id)
    if org is None or org.status == "deleted":
        raise NotFoundError("Organization not found.")

    membership = await MembershipRepository(db).get_by_org_and_user(org_id, principal.user_id)
    if membership is None or membership.status != "active":
        # Return 404 (not 403) so non-members cannot probe whether an org_id exists.
        raise NotFoundError("Organization not found.")

    if org.status == "suspended":
        raise PermissionDeniedError(
            "This organization has been suspended.",
            code="organization_suspended",
        )

    cache_key = rbac_cache_key(org_id, membership.id)
    cached_raw = await redis.get(cache_key)
    if cached_raw is not None:
        cached = json.loads(cached_raw)
        role_name = str(cached["role_name"])
        permissions = frozenset(str(p) for p in cached["permissions"])
    else:
        role = await RoleRepository(db).get_by_id(membership.role_id)
        if role is None:
            raise NotFoundError("Organization not found.")
        role_name = role.name
        permissions = frozenset(role.permissions)
        await redis.set(
            cache_key,
            json.dumps({"role_name": role_name, "permissions": list(role.permissions)}),
            ex=RBAC_CACHE_TTL_SECONDS,
        )

    structlog.contextvars.bind_contextvars(org_id=str(org_id))
    return TenantPrincipal(
        kind="user",
        user_id=principal.user_id,
        session_id=principal.session_id,
        is_platform_admin=principal.is_platform_admin,
        user=principal.user,
        org_id=org_id,
        organization=org,
        membership=membership,
        role_name=role_name,
        permissions=permissions,
    )


def require(permission: str) -> Callable[..., Awaitable[TenantPrincipal]]:
    """Dependency factory enforcing a required organization permission."""

    async def _require_permission(
        tenant: Annotated[TenantPrincipal, Depends(resolve_membership)],
    ) -> TenantPrincipal:
        if permission not in tenant.permissions:
            raise PermissionDeniedError(
                "You do not have permission to perform this action.",
                code="permission_denied",
                details={"required": permission},
            )
        return tenant

    return _require_permission
