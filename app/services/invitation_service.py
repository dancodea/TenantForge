import uuid
from datetime import UTC, datetime, timedelta

from arq import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.config import Settings
from app.core.errors import (
    AuthenticationError,
    ConflictError,
    InternalError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from app.core.permissions import OWNER_ONLY_PERMISSIONS
from app.core.security import generate_refresh_token, hash_token
from app.db.session import set_tenant_context
from app.models.invitation import Invitation
from app.models.membership import Membership
from app.models.role import Role
from app.models.user import User
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.pagination import decode_datetime_cursor, encode_cursor
from app.repositories.plan_repository import PlanRepository
from app.repositories.role_repository import RoleRepository
from app.repositories.user_repository import UserRepository
from app.schemas.invitation import (
    AcceptInvitationResponse,
    CreateInvitationRequest,
    InvitationListResponse,
    InvitationPreviewResponse,
    InvitationResponse,
    UserInvitationListResponse,
    UserInvitationResponse,
)
from app.services.audit_service import actor_from_tenant, record_audit_event, record_outbox_event
from app.services.plan_limits import enforce_plan_count_limit

INVITATION_EXPIRE_DAYS = 7


class InvitationService:
    """Business logic for organization invitations."""

    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        settings: Settings,
        arq_pool: ArqRedis | None = None,
    ) -> None:
        self._session = session
        self._redis = redis
        self._settings = settings
        self._arq_pool = arq_pool
        self._invitations = InvitationRepository(session)
        self._memberships = MembershipRepository(session)
        self._roles = RoleRepository(session)
        self._users = UserRepository(session)
        self._orgs = OrganizationRepository(session)
        self._plans = PlanRepository(session)

    @staticmethod
    def _compute_status(inv: Invitation, now: datetime) -> str:
        if inv.accepted_at is not None:
            return "accepted"
        if inv.revoked_at is not None:
            return "revoked"
        if inv.expires_at <= now:
            return "expired"
        return "pending"

    @classmethod
    def _to_response(cls, inv: Invitation, role_name: str, now: datetime) -> InvitationResponse:
        return InvitationResponse(
            id=inv.id,
            org_id=inv.org_id,
            email=inv.email,
            role_id=inv.role_id,
            role_name=role_name,
            invited_by=inv.invited_by,
            status=cls._compute_status(inv, now),
            expires_at=inv.expires_at,
            accepted_at=inv.accepted_at,
            revoked_at=inv.revoked_at,
            created_at=inv.created_at,
        )

    async def _enqueue_invitation_email(
        self,
        *,
        to_email: str,
        org_name: str,
        role_name: str,
        inviter_name: str,
        raw_token: str,
    ) -> None:
        if self._arq_pool is None:
            return
        accept_url = f"{self._settings.app_base_url}/invitations/{raw_token}"
        await self._arq_pool.enqueue_job(
            "send_email_task",
            to_email=to_email,
            subject=f"You're invited to join {org_name} on TenantForge",
            template_name="invitation",
            context={
                "org_name": org_name,
                "role_name": role_name,
                "inviter_name": inviter_name,
                "token": raw_token,
                "accept_url": accept_url,
            },
        )

    async def create_invitation(
        self,
        tenant: TenantPrincipal,
        payload: CreateInvitationRequest,
    ) -> InvitationResponse:
        """Invite an email address to join the organization."""
        email = str(payload.email).strip().lower()

        allowed_domains = (tenant.organization.settings or {}).get("allowed_email_domains") or []
        if allowed_domains:
            domain = email.rsplit("@", 1)[-1].lower()
            if domain not in [str(d).lower() for d in allowed_domains]:
                raise UnprocessableError(
                    "Email domain is not allowed by organization settings.",
                    details={"domain": domain},
                )

        plan = await self._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")
        current_members = await self._memberships.count_active_for_org(tenant.org_id)
        enforce_plan_count_limit(
            plan,
            limit_key="members",
            current_count=current_members,
            resource_label="members",
        )

        role: Role | None
        if payload.role_id is not None:
            role = await self._roles.get_by_id(payload.role_id)
        else:
            default_role_name = str(
                (tenant.organization.settings or {}).get("default_role", "member")
            )
            role = await self._roles.get_by_name(tenant.org_id, default_role_name)

        if role is None:
            raise NotFoundError("Role not found.")
        if role.name == "owner" or (set(role.permissions) & OWNER_ONLY_PERMISSIONS):
            raise PermissionDeniedError("Cannot invite a user directly as owner.")

        missing_perms = sorted(set(role.permissions) - tenant.permissions)
        if missing_perms:
            raise PermissionDeniedError(
                "You cannot invite a member with permissions you do not hold.",
                details={"missing": missing_perms},
            )

        existing_user = await self._users.get_by_email(email)
        if existing_user is not None:
            existing_membership = await self._memberships.get_by_org_and_user(
                tenant.org_id,
                existing_user.id,
            )
            if existing_membership is not None and existing_membership.status == "active":
                raise ConflictError("User is already a member of this organization.")

        now = datetime.now(UTC)
        await self._invitations.revoke_active_for_email(tenant.org_id, email, now)

        raw_token = generate_refresh_token()
        inv = Invitation(
            org_id=tenant.org_id,
            email=email,
            role_id=role.id,
            token_hash=hash_token(raw_token),
            invited_by=tenant.user_id,
            expires_at=now + timedelta(days=INVITATION_EXPIRE_DAYS),
        )
        await self._invitations.create(inv)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="invitation.created",
            resource_type="invitation",
            resource_id=inv.id,
            metadata={"email": email, "role": role.name},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="invitation.created",
            data={
                "invitation_id": str(inv.id),
                "email": email,
                "role_name": role.name,
            },
        )
        await self._session.commit()

        inviter_name = tenant.user.full_name if tenant.user else "A team administrator"
        await self._enqueue_invitation_email(
            to_email=email,
            org_name=tenant.organization.name,
            role_name=role.name,
            inviter_name=inviter_name,
            raw_token=raw_token,
        )
        return self._to_response(inv, role.name, now)

    async def list_invitations(
        self,
        tenant: TenantPrincipal,
        *,
        limit: int = 25,
        cursor: str | None = None,
        status_filter: str | None = None,
    ) -> InvitationListResponse:
        """List pending and past invitations for the organization."""
        decoded_cursor: tuple[datetime, uuid.UUID] | None = None
        if cursor is not None:
            decoded_cursor = decode_datetime_cursor(cursor)

        now = datetime.now(UTC)
        rows = await self._invitations.list_for_org(
            tenant.org_id,
            limit=limit,
            cursor=decoded_cursor,
            status_filter=status_filter,
            now=now,
        )
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        next_cursor = (
            encode_cursor(page_rows[-1][0].created_at, page_rows[-1][0].id) if has_more else None
        )
        return InvitationListResponse(
            data=[
                self._to_response(inv, role.name if role else "deleted-role", now)
                for inv, role in page_rows
            ],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def revoke_invitation(
        self,
        tenant: TenantPrincipal,
        invitation_id: uuid.UUID,
    ) -> None:
        """Revoke a pending invitation."""
        inv = await self._invitations.get_by_id_for_update(invitation_id)
        if inv is None:
            raise NotFoundError("Invitation not found.")
        if inv.accepted_at is not None or inv.revoked_at is not None:
            raise ConflictError("Invitation has already been accepted or revoked.")
        inv.revoked_at = datetime.now(UTC)
        await self._session.flush()
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="invitation.revoked",
            resource_type="invitation",
            resource_id=inv.id,
            metadata={"email": inv.email},
        )

    async def resend_invitation(
        self,
        tenant: TenantPrincipal,
        invitation_id: uuid.UUID,
    ) -> InvitationResponse:
        """Rotate token and re-send invitation email."""
        inv = await self._invitations.get_by_id_for_update(invitation_id)
        if inv is None:
            raise NotFoundError("Invitation not found.")
        if inv.accepted_at is not None or inv.revoked_at is not None:
            raise ConflictError("Invitation has already been accepted or revoked.")

        role = await self._roles.get_by_id(inv.role_id) if inv.role_id else None
        if role is None:
            raise NotFoundError("Role not found.")

        now = datetime.now(UTC)
        raw_token = generate_refresh_token()
        inv.token_hash = hash_token(raw_token)
        inv.expires_at = now + timedelta(days=INVITATION_EXPIRE_DAYS)
        await self._session.commit()

        inviter_name = tenant.user.full_name if tenant.user else "A team administrator"
        await self._enqueue_invitation_email(
            to_email=inv.email,
            org_name=tenant.organization.name,
            role_name=role.name,
            inviter_name=inviter_name,
            raw_token=raw_token,
        )
        return self._to_response(inv, role.name, now)

    async def preview_invitation(self, token: str) -> InvitationPreviewResponse:
        """Show organization name and role for a public invitation token."""
        row = await self._invitations.get_by_token_hash_public(hash_token(token))
        if row is None or row["org_status"] == "deleted":
            raise NotFoundError("Invitation not found.")
        if row["accepted_at"] is not None or row["revoked_at"] is not None:
            raise ConflictError("Invitation has already been accepted or revoked.")

        now = datetime.now(UTC)
        if row["expires_at"] <= now:
            raise AuthenticationError("Invitation has expired.", code="token_expired")

        return InvitationPreviewResponse(
            org_id=row["org_id"],
            org_name=row["org_name"],
            org_slug=row["org_slug"],
            email=row["email"],
            role_name=row["role_name"],
            expires_at=row["expires_at"],
        )

    async def accept_invitation(self, user: User, token: str) -> AcceptInvitationResponse:
        """Accept an invitation as a verified user whose email matches."""
        row = await self._invitations.get_by_token_hash_public(hash_token(token))
        if row is None or row["org_status"] == "deleted":
            raise NotFoundError("Invitation not found.")
        if row["org_status"] == "suspended":
            raise PermissionDeniedError(
                "This organization has been suspended.",
                code="organization_suspended",
            )
        if row["accepted_at"] is not None or row["revoked_at"] is not None:
            raise ConflictError("Invitation has already been accepted or revoked.")

        now = datetime.now(UTC)
        if row["expires_at"] <= now:
            raise AuthenticationError("Invitation has expired.", code="token_expired")

        if user.email.strip().lower() != str(row["email"]).strip().lower():
            raise PermissionDeniedError(
                "This invitation is addressed to a different email address.",
                code="permission_denied",
            )

        org_id: uuid.UUID = row["org_id"]
        await set_tenant_context(self._session, org_id)

        inv = await self._invitations.get_by_id_for_update(row["id"])
        if inv is None or inv.accepted_at is not None or inv.revoked_at is not None:
            raise ConflictError("Invitation has already been accepted or revoked.")
        if inv.role_id is None:
            raise NotFoundError("Invited role no longer exists.")

        existing_membership = await self._memberships.get_by_org_and_user(org_id, user.id)
        if existing_membership is not None and existing_membership.status == "active":
            raise ConflictError("You are already a member of this organization.")

        org = await self._orgs.get_by_id(org_id)
        if org is None or org.status != "active":
            raise NotFoundError("Organization not found.")
        plan = await self._plans.get_by_id(org.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")

        current_members = await self._memberships.count_active_for_org(org_id)
        enforce_plan_count_limit(
            plan,
            limit_key="members",
            current_count=current_members,
            resource_label="members",
        )

        membership = Membership(
            org_id=org_id,
            user_id=user.id,
            role_id=inv.role_id,
            status="active",
            joined_at=now,
        )
        await self._memberships.create(membership)
        inv.accepted_at = now
        await self._session.flush()

        await record_audit_event(
            self._session,
            org_id=org_id,
            actor_type="user",
            actor_id=user.id,
            action="member.joined",
            resource_type="membership",
            resource_id=membership.id,
            metadata={"email": user.email, "role_name": str(row["role_name"])},
        )
        await record_outbox_event(
            self._session,
            org_id=org_id,
            event_type="member.joined",
            data={
                "user_id": str(user.id),
                "email": user.email,
                "role_name": str(row["role_name"]),
            },
        )

        return AcceptInvitationResponse(
            org_id=org_id,
            org_name=str(row["org_name"]),
            org_slug=str(row["org_slug"]),
            role_id=inv.role_id,
            role_name=str(row["role_name"]),
            joined_at=membership.joined_at,
        )

    async def list_user_invitations(self, user: User) -> UserInvitationListResponse:
        """List pending invitations addressed to the current user's email."""
        rows = await self._invitations.list_pending_for_email(user.email)
        return UserInvitationListResponse(
            data=[UserInvitationResponse.model_validate(row) for row in rows]
        )
