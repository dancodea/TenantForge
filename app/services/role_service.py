import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, invalidate_org_permission_cache
from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.permissions import (
    OWNER_ONLY_PERMISSIONS,
    PERMISSION_DESCRIPTIONS,
    PERMISSION_SET,
)
from app.models.role import Role
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.role_repository import RoleRepository
from app.schemas.role import (
    CreateRoleRequest,
    PermissionInfoResponse,
    PermissionListResponse,
    RoleListResponse,
    RoleResponse,
    UpdateRoleRequest,
)
from app.services.audit_service import actor_from_tenant, record_audit_event


class RoleService:
    """Business logic for organization RBAC roles and permission rules."""

    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self._session = session
        self._redis = redis
        self._roles = RoleRepository(session)
        self._invitations = InvitationRepository(session)

    @staticmethod
    def list_permissions() -> PermissionListResponse:
        """Return the fixed list of platform permissions and descriptions."""
        return PermissionListResponse(
            data=[
                PermissionInfoResponse(name=name, description=desc)
                for name, desc in PERMISSION_DESCRIPTIONS.items()
            ]
        )

    @staticmethod
    def _validate_permissions(
        requested: list[str],
        caller_permissions: frozenset[str],
    ) -> list[str]:
        deduped = list(dict.fromkeys(p.strip() for p in requested if p.strip()))
        if not deduped:
            raise ValidationError(
                "At least one permission must be specified.",
                details={"field": "permissions"},
            )

        unknown = sorted(set(deduped) - PERMISSION_SET)
        if unknown:
            raise ValidationError(
                f"Unknown permission(s): {', '.join(unknown)}.",
                details={"field": "permissions", "unknown": unknown},
            )

        forbidden_owner_perms = sorted(set(deduped) & OWNER_ONLY_PERMISSIONS)
        if forbidden_owner_perms:
            raise PermissionDeniedError(
                "Custom roles cannot contain owner-only permissions.",
                details={"forbidden": forbidden_owner_perms},
            )

        missing_from_caller = sorted(set(deduped) - caller_permissions)
        if missing_from_caller:
            raise PermissionDeniedError(
                "You cannot grant permissions that you do not hold.",
                details={"missing": missing_from_caller},
            )

        return deduped

    @staticmethod
    def _to_response(role: Role, member_count: int) -> RoleResponse:
        return RoleResponse(
            id=role.id,
            org_id=role.org_id,
            name=role.name,
            description=role.description,
            permissions=list(role.permissions),
            is_system=role.is_system,
            member_count=member_count,
            created_at=role.created_at,
            updated_at=role.updated_at,
        )

    async def list_roles(self, tenant: TenantPrincipal) -> RoleListResponse:
        """List all system and custom roles with member counts."""
        rows = await self._roles.list_with_member_counts(tenant.org_id)
        return RoleListResponse(data=[self._to_response(role, count) for role, count in rows])

    async def get_role(self, tenant: TenantPrincipal, role_id: uuid.UUID) -> RoleResponse:
        """Return one role in the organization."""
        role = await self._roles.get_by_id(role_id)
        if role is None:
            raise NotFoundError("Role not found.")
        count = await self._roles.count_members(tenant.org_id, role.id)
        return self._to_response(role, count)

    async def create_role(
        self,
        tenant: TenantPrincipal,
        payload: CreateRoleRequest,
    ) -> RoleResponse:
        """Create a custom role enforcing anti-escalation rules."""
        name = payload.name.strip()
        if not name:
            raise ValidationError("Role name must not be blank.", details={"field": "name"})

        existing = await self._roles.get_by_name(tenant.org_id, name)
        if existing is not None:
            raise ConflictError("A role with this name already exists in this organization.")

        permissions = self._validate_permissions(payload.permissions, tenant.permissions)
        role = Role(
            org_id=tenant.org_id,
            name=name,
            description=payload.description.strip(),
            permissions=permissions,
            is_system=False,
        )
        try:
            await self._roles.create(role)
        except IntegrityError as exc:
            raise ConflictError(
                "A role with this name already exists in this organization."
            ) from exc

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="role.created",
            resource_type="role",
            resource_id=role.id,
            metadata={"name": role.name, "permissions": list(role.permissions)},
        )
        return self._to_response(role, 0)

    async def update_role(
        self,
        tenant: TenantPrincipal,
        role_id: uuid.UUID,
        payload: UpdateRoleRequest,
    ) -> RoleResponse:
        """Edit a custom role and invalidate cached permissions."""
        role = await self._roles.get_by_id(role_id)
        if role is None:
            raise NotFoundError("Role not found.")
        if role.is_system:
            raise PermissionDeniedError("System roles cannot be modified.")

        if payload.name is not None:
            new_name = payload.name.strip()
            if not new_name:
                raise ValidationError("Role name must not be blank.", details={"field": "name"})
            if new_name != role.name:
                existing = await self._roles.get_by_name(tenant.org_id, new_name)
                if existing is not None and existing.id != role.id:
                    raise ConflictError(
                        "A role with this name already exists in this organization."
                    )
                role.name = new_name

        if payload.description is not None:
            role.description = payload.description.strip()

        if payload.permissions is not None:
            role.permissions = self._validate_permissions(payload.permissions, tenant.permissions)

        await self._session.flush()
        await self._session.refresh(role)
        await invalidate_org_permission_cache(self._redis, tenant.org_id)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="role.updated",
            resource_type="role",
            resource_id=role.id,
            metadata={"name": role.name, "permissions": list(role.permissions)},
        )

        count = await self._roles.count_members(tenant.org_id, role.id)
        return self._to_response(role, count)

    async def delete_role(self, tenant: TenantPrincipal, role_id: uuid.UUID) -> None:
        """Delete an unused custom role."""
        role = await self._roles.get_by_id(role_id)
        if role is None:
            raise NotFoundError("Role not found.")
        if role.is_system:
            raise ConflictError("System roles cannot be deleted.")

        member_count = await self._roles.count_members(tenant.org_id, role.id)
        if member_count > 0:
            raise ConflictError(
                "Cannot delete a role that is currently assigned to members.",
                details={"member_count": member_count},
            )

        pending_invitations = await self._invitations.count_pending_for_role(
            tenant.org_id,
            role.id,
            datetime.now(UTC),
        )
        if pending_invitations > 0:
            raise ConflictError(
                "Cannot delete a role referenced by pending invitations.",
                details={"pending_invitations": pending_invitations},
            )

        role_name = role.name
        await self._roles.delete(role)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="role.deleted",
            resource_type="role",
            resource_id=role_id,
            metadata={"name": role_name},
        )
