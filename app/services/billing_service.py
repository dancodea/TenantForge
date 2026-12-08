from datetime import UTC, datetime, timedelta

from arq import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.errors import ConflictError, InternalError
from app.models.plan import Plan
from app.models.subscription import Subscription
from app.repositories.api_key_repository import ApiKeyRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.plan_repository import PlanRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.subscription_repository import SubscriptionRepository
from app.repositories.user_repository import UserRepository
from app.schemas.billing import (
    ChangeSubscriptionRequest,
    SubscriptionPlanInfo,
    SubscriptionResponse,
)
from app.services.audit_service import actor_from_tenant, record_audit_event, record_outbox_event


class BillingService:
    """Business logic for simulated organization billing and subscriptions."""

    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        arq_pool: ArqRedis | None = None,
    ) -> None:
        self._session = session
        self._redis = redis
        self._arq_pool = arq_pool
        self._plans = PlanRepository(session)
        self._subscriptions = SubscriptionRepository(session)
        self._memberships = MembershipRepository(session)
        self._projects = ProjectRepository(session)
        self._api_keys = ApiKeyRepository(session)
        self._users = UserRepository(session)

    @staticmethod
    def _to_response(sub: Subscription, plan: Plan) -> SubscriptionResponse:
        return SubscriptionResponse(
            id=sub.id,
            org_id=sub.org_id,
            plan=SubscriptionPlanInfo.model_validate(plan),
            status=sub.status,
            current_period_start=sub.current_period_start,
            current_period_end=sub.current_period_end,
            cancel_at_period_end=sub.cancel_at_period_end,
            created_at=sub.created_at,
            updated_at=sub.updated_at,
        )

    async def get_subscription(self, tenant: TenantPrincipal) -> SubscriptionResponse:
        """Return the organization's current active subscription."""
        sub = await self._subscriptions.get_active_for_org(tenant.org_id)
        if sub is None:
            raise InternalError("Active subscription record is missing.")
        plan = await self._plans.get_by_id(sub.plan_id)
        if plan is None:
            raise InternalError("Subscription plan record is missing.")
        return self._to_response(sub, plan)

    async def change_subscription(
        self,
        tenant: TenantPrincipal,
        payload: ChangeSubscriptionRequest,
    ) -> SubscriptionResponse:
        """Upgrade immediately or downgrade after validating current usage fits target limits."""
        current_sub = await self._subscriptions.get_active_for_org(tenant.org_id)
        if current_sub is None:
            raise InternalError("Active subscription record is missing.")
        current_plan = await self._plans.get_by_id(current_sub.plan_id)
        target_plan = await self._plans.get_by_code(payload.plan_code)
        if current_plan is None or target_plan is None:
            raise InternalError("Plan record is missing.")

        if target_plan.id == current_plan.id:
            raise ConflictError("Organization is already subscribed to this plan.")

        now = datetime.now(UTC)
        if target_plan.price_cents < current_plan.price_cents:
            violations: list[dict[str, object]] = []
            checks = [
                ("members", await self._memberships.count_active_for_org(tenant.org_id)),
                ("projects", await self._projects.count_for_org(tenant.org_id)),
                ("api_keys", await self._api_keys.count_active_for_org(tenant.org_id, now)),
            ]
            for limit_key, current_val in checks:
                max_allowed = int(target_plan.limits[limit_key])
                if current_val > max_allowed:
                    violations.append(
                        {
                            "limit": limit_key,
                            "current": current_val,
                            "max": max_allowed,
                        }
                    )
            if violations:
                raise ConflictError(
                    "Cannot downgrade: current usage exceeds target plan limits.",
                    details={"violations": violations},
                )

        current_sub.status = "ended"
        await self._session.flush()

        new_sub = Subscription(
            org_id=tenant.org_id,
            plan_id=target_plan.id,
            status="active",
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
            cancel_at_period_end=False,
        )
        await self._subscriptions.create(new_sub)
        tenant.organization.plan_id = target_plan.id

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="subscription.changed",
            resource_type="subscription",
            resource_id=new_sub.id,
            metadata={"from_plan": current_plan.code, "to_plan": target_plan.code},
        )
        await record_outbox_event(
            self._session,
            org_id=tenant.org_id,
            event_type="subscription.changed",
            data={
                "subscription_id": str(new_sub.id),
                "from_plan": current_plan.code,
                "to_plan": target_plan.code,
            },
        )
        await self._session.commit()
        await self._redis.delete(f"org:plan:{tenant.org_id}")

        if self._arq_pool is not None:
            owner = await self._users.get_by_id(tenant.organization.owner_id)
            if owner is not None:
                await self._arq_pool.enqueue_job(
                    "send_email_task",
                    to_email=owner.email,
                    subject=f"Subscription plan updated for {tenant.organization.name}",
                    template_name="plan_changed",
                    context={
                        "full_name": owner.full_name,
                        "org_name": tenant.organization.name,
                        "previous_plan": current_plan.name,
                        "new_plan": target_plan.name,
                    },
                )

        return self._to_response(new_sub, target_plan)

    async def cancel_subscription(self, tenant: TenantPrincipal) -> SubscriptionResponse:
        """Schedule the active subscription to revert to Free at period end."""
        sub = await self._subscriptions.get_active_for_org(tenant.org_id)
        if sub is None:
            raise InternalError("Active subscription record is missing.")
        plan = await self._plans.get_by_id(sub.plan_id)
        if plan is None:
            raise InternalError("Subscription plan record is missing.")

        if plan.code == "free":
            raise ConflictError("Free plan cannot be cancelled.")
        if sub.cancel_at_period_end:
            raise ConflictError("Subscription is already scheduled for cancellation.")

        sub.cancel_at_period_end = True
        await self._session.flush()
        await self._session.refresh(sub)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="subscription.cancelled",
            resource_type="subscription",
            resource_id=sub.id,
            metadata={"plan_code": plan.code},
        )
        return self._to_response(sub, plan)

    async def resume_subscription(self, tenant: TenantPrincipal) -> SubscriptionResponse:
        """Clear a pending cancellation before period end."""
        sub = await self._subscriptions.get_active_for_org(tenant.org_id)
        if sub is None:
            raise InternalError("Active subscription record is missing.")
        plan = await self._plans.get_by_id(sub.plan_id)
        if plan is None:
            raise InternalError("Subscription plan record is missing.")

        if not sub.cancel_at_period_end:
            raise ConflictError("Subscription is not scheduled for cancellation.")

        sub.cancel_at_period_end = False
        await self._session.flush()
        await self._session.refresh(sub)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="subscription.resumed",
            resource_type="subscription",
            resource_id=sub.id,
            metadata={"plan_code": plan.code},
        )
        return self._to_response(sub, plan)
