import uuid
from datetime import UTC, datetime, timedelta

from arq import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.errors import (
    ConflictError,
    InternalError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.permissions import API_KEY_ALLOWED_PERMISSIONS, PERMISSION_SET
from app.core.security import generate_api_key
from app.models.api_key import ApiKey
from app.repositories.api_key_repository import ApiKeyRepository
from app.repositories.plan_repository import PlanRepository
from app.schemas.api_key import (
    ApiKeyCreatedResponse,
    ApiKeyListResponse,
    ApiKeyResponse,
    CreateApiKeyRequest,
    UpdateApiKeyRequest,
)
from app.services.audit_service import actor_from_tenant, record_audit_event, record_outbox_event
from app.services.plan_limits import enforce_plan_count_limit

ROTATION_GRACE_HOURS = 24


class ApiKeyService:
    """Business logic for scoped machine API keys."""

    def __init__(
        self,
        session: AsyncSession,
        arq_pool: ArqRedis | None = None,
    ) -> None:
        self._session = session
        self._arq_pool = arq_pool
        self._keys = ApiKeyRepository(session)
        self._plans = PlanRepository(session)

    @staticmethod
    def _validate_scopes(
        requested: list[str],
        caller_permissions: frozenset[str],
    ) -> list[str]:
        deduped = list(dict.fromkeys(s.strip() for s in requested if s.strip()))
        if not deduped:
            raise ValidationError(
                "At least one scope must be specified.",
                details={"field": "scopes"},
            )

        unknown = sorted(set(deduped) - PERMISSION_SET)
        if unknown:
            raise ValidationError(
                f"Unknown scope(s): {', '.join(unknown)}.",
                details={"field": "scopes", "unknown": unknown},
            )

        disallowed = sorted(set(deduped) - API_KEY_ALLOWED_PERMISSIONS)
        if disallowed:
            raise PermissionDeniedError(
                "API keys may only hold resource scopes (projects, tasks, usage:read).",
                details={"disallowed": disallowed},
            )

        missing = sorted(set(deduped) - caller_permissions)
        if missing:
            raise PermissionDeniedError(
                "You cannot grant API key scopes that you do not hold.",
                details={"missing": missing},
            )

        return deduped

    @staticmethod
    def _validate_expiry(expires_at: datetime | None, now: datetime) -> datetime | None:
        if expires_at is None:
            return None
        normalized = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
        if normalized <= now:
            raise ValidationError(
                "Expiration timestamp must be in the future.",
                details={"field": "expires_at"},
            )
        return normalized

    async def _enqueue_created_email(
        self,
        tenant: TenantPrincipal,
        *,
        key_name: str,
        prefix: str,
        scopes: list[str],
    ) -> None:
        if self._arq_pool is None or tenant.user is None:
            return
        await self._arq_pool.enqueue_job(
            "send_email_task",
            to_email=tenant.user.email,
            subject=f"New API key created in {tenant.organization.name}",
            template_name="api_key_created",
            context={
                "full_name": tenant.user.full_name,
                "org_name": tenant.organization.name,
                "key_name": key_name,
                "prefix": prefix,
                "scopes": ", ".join(scopes),
            },
        )

    async def create_key(
        self,
        tenant: TenantPrincipal,
        payload: CreateApiKeyRequest,
    ) -> ApiKeyCreatedResponse:
        """Create a scoped API key and return the plaintext secret once."""
        name = payload.name.strip()
        if not name:
            raise ValidationError("API key name must not be blank.", details={"field": "name"})

        now = datetime.now(UTC)
        scopes = self._validate_scopes(payload.scopes, tenant.permissions)
        expires_at = self._validate_expiry(payload.expires_at, now)

        plan = await self._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")
        active_count = await self._keys.count_active_for_org(tenant.org_id, now)
        enforce_plan_count_limit(
            plan,
            limit_key="api_keys",
            current_count=active_count,
            resource_label="API keys",
        )

        full_key, prefix, key_hash = generate_api_key()
        record = ApiKey(
            org_id=tenant.org_id,
            name=name,
            prefix=prefix,
            key_hash=key_hash,
            scopes=scopes,
            created_by=tenant.user_id,
            expires_at=expires_at,
        )
        await self._keys.create(record)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="api_key.created",
            resource_type="api_key",
            resource_id=record.id,
            metadata={"name": record.name, "prefix": record.prefix, "scopes": scopes},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="api_key.created",
            data={
                "api_key_id": str(record.id),
                "name": record.name,
                "prefix": record.prefix,
                "scopes": scopes,
            },
        )
        await self._session.commit()

        await self._enqueue_created_email(
            tenant,
            key_name=record.name,
            prefix=record.prefix,
            scopes=scopes,
        )

        base = ApiKeyResponse.model_validate(record)
        return ApiKeyCreatedResponse(**base.model_dump(), key=full_key)

    async def list_keys(
        self,
        tenant: TenantPrincipal,
        *,
        limit: int = 25,
        cursor: str | None = None,
        include_revoked: bool = False,
    ) -> ApiKeyListResponse:
        """List organization API keys by prefix (never secrets)."""
        items, next_cursor, has_more = await self._keys.list_for_org(
            tenant.org_id,
            limit=limit,
            cursor=cursor,
            include_revoked=include_revoked,
        )
        return ApiKeyListResponse(
            data=[ApiKeyResponse.model_validate(k) for k in items],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def get_key(self, key_id: uuid.UUID) -> ApiKeyResponse:
        """Fetch one API key metadata record."""
        record = await self._keys.get_by_id(key_id)
        if record is None:
            raise NotFoundError("API key not found.")
        return ApiKeyResponse.model_validate(record)

    async def update_key(
        self,
        tenant: TenantPrincipal,
        key_id: uuid.UUID,
        payload: UpdateApiKeyRequest,
    ) -> ApiKeyResponse:
        """Rename, change scopes, or update expiry of an active API key."""
        record = await self._keys.get_by_id_for_update(key_id)
        if record is None:
            raise NotFoundError("API key not found.")
        if record.revoked_at is not None:
            raise ConflictError("Revoked API keys cannot be modified.")

        now = datetime.now(UTC)
        fields_set = payload.model_fields_set
        if "name" in fields_set and payload.name is not None:
            cleaned = payload.name.strip()
            if not cleaned:
                raise ValidationError("API key name must not be blank.", details={"field": "name"})
            record.name = cleaned
        if "scopes" in fields_set and payload.scopes is not None:
            record.scopes = self._validate_scopes(payload.scopes, tenant.permissions)
        if "expires_at" in fields_set:
            record.expires_at = self._validate_expiry(payload.expires_at, now)

        await self._session.flush()
        await self._session.refresh(record)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="api_key.updated",
            resource_type="api_key",
            resource_id=record.id,
            metadata={"name": record.name, "prefix": record.prefix, "scopes": list(record.scopes)},
        )
        return ApiKeyResponse.model_validate(record)

    async def rotate_key(
        self,
        tenant: TenantPrincipal,
        key_id: uuid.UUID,
    ) -> ApiKeyCreatedResponse:
        """Create a replacement key and give the old key a 24-hour grace period."""
        old_key = await self._keys.get_by_id_for_update(key_id)
        if old_key is None:
            raise NotFoundError("API key not found.")
        if old_key.revoked_at is not None:
            raise ConflictError("Revoked API keys cannot be rotated.")

        now = datetime.now(UTC)
        if old_key.expires_at is not None and old_key.expires_at <= now:
            raise ConflictError("Expired API keys cannot be rotated.")

        grace_expiry = now + timedelta(hours=ROTATION_GRACE_HOURS)
        if old_key.expires_at is None or old_key.expires_at > grace_expiry:
            old_key.expires_at = grace_expiry

        full_key, prefix, key_hash = generate_api_key()
        new_key = ApiKey(
            org_id=tenant.org_id,
            name=old_key.name,
            prefix=prefix,
            key_hash=key_hash,
            scopes=list(old_key.scopes),
            created_by=tenant.user_id,
            expires_at=None,
        )
        await self._keys.create(new_key)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="api_key.rotated",
            resource_type="api_key",
            resource_id=new_key.id,
            metadata={
                "previous_key_id": str(old_key.id),
                "previous_prefix": old_key.prefix,
                "new_prefix": new_key.prefix,
            },
        )
        await self._session.commit()

        await self._enqueue_created_email(
            tenant,
            key_name=new_key.name,
            prefix=new_key.prefix,
            scopes=list(new_key.scopes),
        )

        base = ApiKeyResponse.model_validate(new_key)
        return ApiKeyCreatedResponse(**base.model_dump(), key=full_key)

    async def revoke_key(self, tenant: TenantPrincipal, key_id: uuid.UUID) -> None:
        """Revoke an API key immediately."""
        record = await self._keys.get_by_id_for_update(key_id)
        if record is None:
            raise NotFoundError("API key not found.")
        if record.revoked_at is not None:
            raise ConflictError("API key is already revoked.")
        record.revoked_at = datetime.now(UTC)
        await self._session.flush()
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="api_key.revoked",
            resource_type="api_key",
            resource_id=record.id,
            metadata={"name": record.name, "prefix": record.prefix},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="api_key.revoked",
            data={
                "api_key_id": str(record.id),
                "name": record.name,
                "prefix": record.prefix,
            },
        )
