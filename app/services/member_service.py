import uuid
from datetime import datetime

from arq import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    TenantPrincipal,
    invalidate_org_permission_cache,
    rbac_cache_key,
)
from app.core.errors import (
    AuthenticationError,
    ConflictError,
    InternalError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
    ValidationError,
)
from app.core.permissions import OWNER_ONLY_PERMISSIONS
from app.core.security import verify_password
from app.repositories.membership_repository import MembershipRepository
from app.repositories.pagination import decode_datetime_cursor, encode_cursor
from app.repositories.role_repository import RoleRepository
from app.repositories.user_repository import UserRepository
from app.schemas.member import (
    MemberListResponse,
    MemberResponse,
    TransferOwnershipRequest,
    UpdateMemberRoleRequest,
)
from app.schemas.organization import OrganizationResponse
from app.services.audit_service import actor_from_tenant, record_audit_event, record_outbox_event
from app.services.organization_service import OrganizationService


class MemberService:
    """Business logic for organization member management and ownership transfer."""

    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        arq_pool: ArqRedis | None = None,
    ) -> None:
        self._session = session
        self._redis = redis
        self._arq_pool = arq_pool
        self._memberships = MembershipRepository(session)
        self._roles = RoleRepository(session)
        self._users = UserRepository(session)

    async def list_members(
        self,
        tenant: TenantPrincipal,
        *,
        limit: int = 25,
        cursor: str | None = None,
        q: str | None = None,
        role_name: str | None = None,
        role_id: uuid.UUID | None = None,
    ) -> MemberListResponse:
        """List active members using keyset pagination and optional search/role filters."""
        decoded_cursor: tuple[datetime, uuid.UUID] | None = None
        if cursor is not None:
            decoded_cursor = decode_datetime_cursor(cursor)

        rows = await self._memberships.list_for_org(
            tenant.org_id,
            limit=limit,
            cursor=decoded_cursor,
            query=q.strip() if q else None,
            role_name=role_name.strip() if role_name else None,
            role_id=role_id,
        )
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        next_cursor = (
            encode_cursor(page_rows[-1][0].joined_at, page_rows[-1][0].id) if has_more else None
        )

        return MemberListResponse(
            data=[
                MemberResponse(
                    user_id=user.id,
                    email=user.email,
                    full_name=user.full_name,
                    role_id=role.id,
                    role_name=role.name,
                    status=membership.status,
                    joined_at=membership.joined_at,
                )
                for membership, user, role in page_rows
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def get_member(
        self,
        tenant: TenantPrincipal,
        target_user_id: uuid.UUID,
    ) -> MemberResponse:
        """Fetch one active member with role and join timestamp."""
        detail = await self._memberships.get_detail(tenant.org_id, target_user_id)
        if detail is None:
            raise NotFoundError("Member not found.")
        membership, user, role = detail
        return MemberResponse(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role_id=role.id,
            role_name=role.name,
            status=membership.status,
            joined_at=membership.joined_at,
        )

    async def update_member_role(
        self,
        tenant: TenantPrincipal,
        target_user_id: uuid.UUID,
        payload: UpdateMemberRoleRequest,
    ) -> MemberResponse:
        """Change another member's role while enforcing RBAC anti-escalation rules."""
        if target_user_id == tenant.user_id:
            raise PermissionDeniedError("You cannot change your own role.")

        detail = await self._memberships.get_detail(tenant.org_id, target_user_id)
        if detail is None:
            raise NotFoundError("Member not found.")
        membership, user, current_role = detail

        if target_user_id == tenant.organization.owner_id or current_role.name == "owner":
            raise ConflictError(
                "Cannot change the organization owner's role. Use transfer-ownership instead."
            )

        new_role = await self._roles.get_by_id(payload.role_id)
        if new_role is None:
            raise NotFoundError("Role not found.")

        if new_role.name == "owner" or (set(new_role.permissions) & OWNER_ONLY_PERMISSIONS):
            raise PermissionDeniedError(
                "Ownership can only be assigned through transfer-ownership."
            )

        missing_perms = sorted(set(new_role.permissions) - tenant.permissions)
        if missing_perms:
            raise PermissionDeniedError(
                "You cannot assign a role containing permissions you do not hold.",
                details={"missing": missing_perms},
            )

        membership.role_id = new_role.id
        await self._session.flush()
        await self._redis.delete(rbac_cache_key(tenant.org_id, membership.id))

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="member.role_changed",
            resource_type="membership",
            resource_id=membership.id,
            metadata={
                "user_id": str(user.id),
                "from_role": current_role.name,
                "to_role": new_role.name,
            },
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="member.role_changed",
            data={
                "user_id": str(user.id),
                "from_role": current_role.name,
                "to_role": new_role.name,
            },
        )

        return MemberResponse(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role_id=new_role.id,
            role_name=new_role.name,
            status=membership.status,
            joined_at=membership.joined_at,
        )

    async def remove_member(
        self,
        tenant: TenantPrincipal,
        target_user_id: uuid.UUID,
    ) -> None:
        """Remove a non-owner member from the organization."""
        if target_user_id == tenant.organization.owner_id:
            raise ConflictError("Cannot remove the organization owner.")

        membership = await self._memberships.get_by_org_and_user(tenant.org_id, target_user_id)
        if membership is None or membership.status != "active":
            raise NotFoundError("Member not found.")

        membership_id = membership.id
        await self._memberships.delete(membership)
        await self._redis.delete(rbac_cache_key(tenant.org_id, membership_id))

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="member.removed",
            resource_type="membership",
            resource_id=membership_id,
            metadata={"removed_user_id": str(target_user_id)},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="member.removed",
            data={"user_id": str(target_user_id)},
        )

    async def leave_organization(self, tenant: TenantPrincipal) -> None:
        """Allow a non-owner member to leave the organization."""
        if tenant.user_id == tenant.organization.owner_id:
            raise ConflictError("Organization owner must transfer ownership before leaving.")
        if tenant.membership is None:
            raise NotFoundError("Membership not found.")

        membership_id = tenant.membership.id
        await self._memberships.delete(tenant.membership)
        await self._redis.delete(rbac_cache_key(tenant.org_id, membership_id))

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="member.left",
            resource_type="membership",
            resource_id=membership_id,
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="member.removed",
            data={"user_id": str(tenant.user_id)},
        )

    async def transfer_ownership(
        self,
        tenant: TenantPrincipal,
        payload: TransferOwnershipRequest,
    ) -> OrganizationResponse:
        """Transfer organization ownership to another active member."""
        if tenant.user is None or not verify_password(payload.password, tenant.user.password_hash):
            raise AuthenticationError(
                "Invalid password.",
                code="invalid_credentials",
            )

        if payload.new_owner_id == tenant.user_id:
            raise ValidationError(
                "New owner must be a different member.",
                details={"field": "new_owner_id"},
            )

        target_detail = await self._memberships.get_detail(tenant.org_id, payload.new_owner_id)
        if target_detail is None:
            raise UnprocessableError("Target user must be an active member of the organization.")
        target_membership, target_user, _ = target_detail

        if tenant.membership is None:
            raise InternalError("Caller membership record is missing.")

        owner_role = await self._roles.get_by_name(tenant.org_id, "owner")
        admin_role = await self._roles.get_by_name(tenant.org_id, "admin")
        if owner_role is None or admin_role is None:
            raise InternalError("System roles are missing for this organization.")

        previous_owner = tenant.user
        target_membership.role_id = owner_role.id
        tenant.membership.role_id = admin_role.id
        tenant.organization.owner_id = target_user.id

        await self._session.flush()
        await self._session.refresh(tenant.organization)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="organization.ownership_transferred",
            resource_type="organization",
            resource_id=tenant.org_id,
            metadata={
                "previous_owner_id": str(previous_owner.id),
                "new_owner_id": str(target_user.id),
            },
        )
        await self._session.commit()
        await invalidate_org_permission_cache(self._redis, tenant.org_id)

        if self._arq_pool is not None:
            for recipient in (previous_owner, target_user):
                await self._arq_pool.enqueue_job(
                    "send_email_task",
                    to_email=recipient.email,
                    subject=f"Ownership transferred for {tenant.organization.name}",
                    template_name="ownership_transferred",
                    context={
                        "recipient_name": recipient.full_name,
                        "org_name": tenant.organization.name,
                        "previous_owner_name": previous_owner.full_name,
                        "new_owner_name": target_user.full_name,
                    },
                )

        org_service = OrganizationService(self._session, self._redis)
        plan = await org_service._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")
        return org_service.to_response(tenant.organization, plan, role_name="admin")
