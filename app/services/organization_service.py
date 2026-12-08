import re
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, invalidate_org_permission_cache
from app.core.errors import ConflictError, InternalError, UnprocessableError, ValidationError
from app.core.permissions import SYSTEM_ROLES
from app.db.base import uuid7
from app.db.session import set_tenant_context
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.plan import Plan
from app.models.role import Role
from app.models.subscription import Subscription
from app.models.user import User
from app.repositories.membership_repository import MembershipRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.plan_repository import PlanRepository
from app.repositories.role_repository import RoleRepository
from app.repositories.subscription_repository import SubscriptionRepository
from app.schemas.organization import (
    SLUG_PATTERN,
    CreateOrganizationRequest,
    DeleteOrganizationRequest,
    OrganizationPlanSummary,
    OrganizationResponse,
    OrganizationSettingsSchema,
    UpdateOrganizationRequest,
    UpdateOrganizationSettingsRequest,
)
from app.services.audit_service import actor_from_tenant, record_audit_event


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:80].strip("-")


def _validate_slug(slug: str) -> str:
    cleaned = slug.strip().lower()
    if len(cleaned) < 2 or not SLUG_PATTERN.match(cleaned):
        raise ValidationError(
            "Slug must be 2-80 lowercase alphanumeric characters or hyphens.",
            details={"field": "slug"},
        )
    return cleaned


class OrganizationService:
    """Business logic for organization creation, settings, updates, and deletion."""

    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self._session = session
        self._redis = redis
        self._orgs = OrganizationRepository(session)
        self._plans = PlanRepository(session)
        self._roles = RoleRepository(session)
        self._memberships = MembershipRepository(session)
        self._subscriptions = SubscriptionRepository(session)

    @staticmethod
    def to_response(
        org: Organization,
        plan: Plan,
        *,
        role_name: str | None = None,
    ) -> OrganizationResponse:
        """Build OrganizationResponse from ORM models."""
        return OrganizationResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            status=org.status,
            owner_id=org.owner_id,
            plan=OrganizationPlanSummary.model_validate(plan),
            settings=OrganizationSettingsSchema.model_validate(org.settings or {}),
            role=role_name,
            created_at=org.created_at,
            updated_at=org.updated_at,
        )

    async def create_organization(
        self,
        owner: User,
        payload: CreateOrganizationRequest,
    ) -> OrganizationResponse:
        """Create an organization, seed system roles, owner membership, and free subscription."""
        name = payload.name.strip()
        if not name:
            raise ValidationError(
                "Organization name must not be blank.",
                details={"field": "name"},
            )

        raw_slug = payload.slug if payload.slug is not None else _slugify(name)
        slug = _validate_slug(raw_slug)

        existing = await self._orgs.get_by_slug(slug)
        if existing is not None:
            raise ConflictError("An organization with this slug already exists.")

        free_plan = await self._plans.get_by_code("free")
        if free_plan is None:
            raise InternalError("Default 'free' plan is not seeded.")

        org_id = uuid7()
        default_settings = OrganizationSettingsSchema().model_dump()
        org = Organization(
            id=org_id,
            name=name,
            slug=slug,
            owner_id=owner.id,
            plan_id=free_plan.id,
            status="active",
            settings=default_settings,
        )
        try:
            await self._orgs.create(org)
        except IntegrityError as exc:
            raise ConflictError("An organization with this slug already exists.") from exc

        # Establish RLS context for this transaction before writing tenant-owned rows.
        await set_tenant_context(self._session, org.id)

        role_records = [
            Role(
                org_id=org.id,
                name=role_name,
                description=description,
                permissions=permissions,
                is_system=True,
            )
            for role_name, (description, permissions) in SYSTEM_ROLES.items()
        ]
        created_roles = await self._roles.create_many(role_records)
        owner_role = next(role for role in created_roles if role.name == "owner")

        now = datetime.now(UTC)
        membership = Membership(
            org_id=org.id,
            user_id=owner.id,
            role_id=owner_role.id,
            status="active",
            joined_at=now,
        )
        await self._memberships.create(membership)

        subscription = Subscription(
            org_id=org.id,
            plan_id=free_plan.id,
            status="active",
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
            cancel_at_period_end=False,
        )
        await self._subscriptions.create(subscription)
        await record_audit_event(
            self._session,
            org_id=org.id,
            actor_type="user",
            actor_id=owner.id,
            action="organization.created",
            resource_type="organization",
            resource_id=org.id,
            metadata={"name": org.name, "slug": org.slug},
        )

        return self.to_response(org, free_plan, role_name="owner")

    async def get_organization(self, tenant: TenantPrincipal) -> OrganizationResponse:
        """Return organization details and plan for an authorized member."""
        plan = await self._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")
        return self.to_response(tenant.organization, plan, role_name=tenant.role_name)

    async def update_organization(
        self,
        tenant: TenantPrincipal,
        payload: UpdateOrganizationRequest,
    ) -> OrganizationResponse:
        """Rename organization or change its unique slug."""
        org = tenant.organization
        if payload.name is not None:
            cleaned_name = payload.name.strip()
            if not cleaned_name:
                raise ValidationError(
                    "Organization name must not be blank.",
                    details={"field": "name"},
                )
            org.name = cleaned_name

        if payload.slug is not None:
            new_slug = _validate_slug(payload.slug)
            if new_slug != org.slug:
                existing = await self._orgs.get_by_slug(new_slug)
                if existing is not None and existing.id != org.id:
                    raise ConflictError("An organization with this slug already exists.")
                org.slug = new_slug

        await self._session.flush()
        await self._session.refresh(org)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=org.id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="organization.updated",
            resource_type="organization",
            resource_id=org.id,
            metadata={"name": org.name, "slug": org.slug},
        )
        plan = await self._plans.get_by_id(org.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")
        return self.to_response(org, plan, role_name=tenant.role_name)

    async def delete_organization(
        self,
        tenant: TenantPrincipal,
        payload: DeleteOrganizationRequest,
    ) -> None:
        """Soft-delete organization after confirming slug and drop cached permissions."""
        org = tenant.organization
        if payload.slug.strip().lower() != org.slug:
            raise ValidationError(
                "Confirmation slug does not match the organization slug.",
                details={"field": "slug"},
            )

        org.status = "deleted"
        org.deleted_at = datetime.now(UTC)
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=org.id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="organization.deleted",
            resource_type="organization",
            resource_id=org.id,
            metadata={"slug": org.slug},
        )
        await self._session.flush()
        await invalidate_org_permission_cache(self._redis, org.id)

    async def get_settings(self, tenant: TenantPrincipal) -> OrganizationSettingsSchema:
        """Return validated organization settings."""
        return OrganizationSettingsSchema.model_validate(tenant.organization.settings or {})

    async def update_settings(
        self,
        tenant: TenantPrincipal,
        payload: UpdateOrganizationSettingsRequest,
    ) -> OrganizationSettingsSchema:
        """Validate and persist updated organization settings."""
        org = tenant.organization
        current = OrganizationSettingsSchema.model_validate(org.settings or {})
        updated_data = current.model_dump()

        if payload.default_role is not None:
            role_name = payload.default_role.strip()
            if role_name == "owner":
                raise UnprocessableError("Default role cannot be 'owner'.")
            role = await self._roles.get_by_name(org.id, role_name)
            if role is None:
                raise UnprocessableError("Default role does not exist in this organization.")
            updated_data["default_role"] = role.name

        if payload.allowed_email_domains is not None:
            updated_data["allowed_email_domains"] = payload.allowed_email_domains

        if payload.timezone is not None:
            updated_data["timezone"] = payload.timezone

        validated = OrganizationSettingsSchema.model_validate(updated_data)
        org.settings = validated.model_dump()
        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=org.id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="organization.settings_updated",
            resource_type="organization",
            resource_id=org.id,
            metadata=org.settings,
        )
        await self._session.flush()
        return validated
