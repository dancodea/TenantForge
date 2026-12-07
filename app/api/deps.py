import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal

import structlog
from arq import ArqRedis
from fastapi import Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError, NotFoundError, PermissionDeniedError
from app.core.security import (
    constant_time_equals,
    decode_access_token,
    hash_token,
    parse_api_key_prefix,
)
from app.db.session import get_db, get_tenant_db
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.user import User
from app.repositories.api_key_repository import ApiKeyRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.role_repository import RoleRepository
from app.repositories.user_repository import UserRepository
from app.services.auth_service import sid_denylist_key

bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)
RBAC_CACHE_TTL_SECONDS = 60
API_KEY_LAST_USED_THROTTLE_SECONDS = 60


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
    """Unified authenticated caller context (user session or API key)."""

    kind: Literal["user", "api_key"]
    user_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    is_platform_admin: bool = False
    user: User | None = None
    api_key_id: uuid.UUID | None = None
    api_key_org_id: uuid.UUID | None = None
    scopes: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class UserPrincipal:
    """Narrowed principal guaranteed to represent a logged-in user session."""

    user_id: uuid.UUID
    session_id: uuid.UUID
    is_platform_admin: bool
    user: User


@dataclass(frozen=True)
class TenantPrincipal:
    """Authenticated caller resolved against a specific tenant organization."""

    kind: Literal["user", "api_key"]
    user_id: uuid.UUID | None
    session_id: uuid.UUID | None
    is_platform_admin: bool
    user: User | None
    org_id: uuid.UUID
    organization: Organization
    membership: Membership | None
    role_name: str
    permissions: frozenset[str]
    api_key_id: uuid.UUID | None = None


def get_redis(request: Request) -> Redis:
    """Return the shared async Redis client from app state."""
    client: Redis = request.app.state.redis
    return client


def get_arq_pool(request: Request) -> ArqRedis:
    """Return the shared ARQ Redis pool from app state."""
    pool: ArqRedis = request.app.state.arq_pool
    return pool


async def _authenticate_api_key(raw_key: str, db: AsyncSession) -> Principal:
    prefix = parse_api_key_prefix(raw_key)
    if prefix is None:
        raise AuthenticationError("Invalid API key.", code="invalid_credentials")

    row = await ApiKeyRepository(db).lookup_by_prefix_public(prefix)
    if row is None or not constant_time_equals(hash_token(raw_key.strip()), str(row["key_hash"])):
        raise AuthenticationError("Invalid API key.", code="invalid_credentials")

    if row["revoked_at"] is not None:
        raise AuthenticationError("API key has been revoked.", code="unauthenticated")

    now = datetime.now(UTC)
    if row["expires_at"] is not None and row["expires_at"] <= now:
        raise AuthenticationError("API key has expired.", code="token_expired")

    key_id: uuid.UUID = row["id"]
    org_id: uuid.UUID = row["org_id"]
    scopes = frozenset(str(s) for s in row["scopes"])

    structlog.contextvars.bind_contextvars(principal_id=f"api_key:{key_id}")
    return Principal(
        kind="api_key",
        api_key_id=key_id,
        api_key_org_id=org_id,
        scopes=scopes,
    )


async def get_current_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    api_key: Annotated[str | None, Depends(api_key_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    """Authenticate either Bearer JWT or X-API-Key and produce a unified Principal."""
    if credentials is not None and api_key is not None:
        raise AuthenticationError(
            "Provide either Authorization Bearer token or X-API-Key, not both.",
            code="unauthenticated",
        )

    if api_key is not None:
        return await _authenticate_api_key(api_key, db)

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


async def get_current_user_principal(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> UserPrincipal:
    """Ensure the caller authenticated with a user session (rejects API keys)."""
    if principal.kind != "user" or principal.user is None or principal.session_id is None:
        raise PermissionDeniedError(
            "API keys cannot be used on this endpoint.",
            code="permission_denied",
        )
    return UserPrincipal(
        user_id=principal.user.id,
        session_id=principal.session_id,
        is_platform_admin=principal.is_platform_admin,
        user=principal.user,
    )


async def get_current_user(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
) -> User:
    """Return the authenticated User ORM model for user-only endpoints."""
    return principal.user


async def require_verified_user(
    principal: Annotated[UserPrincipal, Depends(get_current_user_principal)],
) -> UserPrincipal:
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
    """Resolve user membership or API key org binding under RLS and load permissions."""
    if principal.kind == "api_key":
        if principal.api_key_org_id != org_id or principal.api_key_id is None:
            raise PermissionDeniedError(
                "API key does not belong to this organization.",
                code="permission_denied",
            )
        org = await OrganizationRepository(db).get_by_id(org_id)
        if org is None or org.status == "deleted":
            raise NotFoundError("Organization not found.")
        if org.status == "suspended":
            raise PermissionDeniedError(
                "This organization has been suspended.",
                code="organization_suspended",
            )

        throttle_key = f"apikey:last_used:{principal.api_key_id}"
        if await redis.set(throttle_key, "1", ex=API_KEY_LAST_USED_THROTTLE_SECONDS, nx=True):
            await ApiKeyRepository(db).touch_last_used(
                principal.api_key_id,
                datetime.now(UTC),
            )

        structlog.contextvars.bind_contextvars(org_id=str(org_id))
        return TenantPrincipal(
            kind="api_key",
            user_id=None,
            session_id=None,
            is_platform_admin=False,
            user=None,
            org_id=org_id,
            organization=org,
            membership=None,
            role_name="api_key",
            permissions=principal.scopes,
            api_key_id=principal.api_key_id,
        )

    if principal.user_id is None or principal.user is None:
        raise AuthenticationError("Authentication credentials are invalid.", code="unauthenticated")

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


def require(
    permission: str,
    *,
    allow_api_key: bool = False,
) -> Callable[..., Awaitable[TenantPrincipal]]:
    """Dependency factory enforcing organization permission and API-key opt-in."""

    async def _require_permission(
        tenant: Annotated[TenantPrincipal, Depends(resolve_membership)],
    ) -> TenantPrincipal:
        if tenant.kind == "api_key" and not allow_api_key:
            raise PermissionDeniedError(
                "API keys cannot be used on this endpoint.",
                code="permission_denied",
            )
        if permission not in tenant.permissions:
            raise PermissionDeniedError(
                "You do not have permission to perform this action.",
                code="permission_denied",
                details={"required": permission},
            )
        return tenant

    return _require_permission
