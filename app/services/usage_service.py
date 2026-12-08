import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.errors import InternalError, ValidationError
from app.core.usage_metering import get_monthly_request_count, read_unflushed_daily_for_org
from app.repositories.api_key_repository import ApiKeyRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.plan_repository import PlanRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.usage_repository import UsageRepository
from app.schemas.usage import (
    ApiKeyUsageItem,
    DailyUsagePoint,
    DailyUsageResponse,
    LimitConsumptionItem,
    MonthlyUsageResponse,
    OrganizationLimitsResponse,
    UsageByApiKeyResponse,
    UsageTotalsSchema,
)


class UsageService:
    """Combines persisted usage_daily rows with unflushed Redis counters."""

    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self._session = session
        self._redis = redis
        self._usage = UsageRepository(session)
        self._plans = PlanRepository(session)
        self._memberships = MembershipRepository(session)
        self._projects = ProjectRepository(session)
        self._api_keys = ApiKeyRepository(session)

    @staticmethod
    def _month_bounds(today: date) -> tuple[date, date]:
        return today.replace(day=1), today

    async def get_monthly_usage(self, tenant: TenantPrincipal) -> MonthlyUsageResponse:
        """Return current month totals per metric (DB + unflushed Redis)."""
        today = datetime.now(UTC).date()
        start_date, end_date = self._month_bounds(today)

        totals = await self._usage.sum_by_metric(
            tenant.org_id,
            start_date=start_date,
            end_date=end_date,
        )
        unflushed = await read_unflushed_daily_for_org(self._redis, tenant.org_id)
        for day, _, metric, count in unflushed:
            if start_date <= day <= end_date:
                totals[metric] = totals.get(metric, 0) + count

        return MonthlyUsageResponse(
            period_start=start_date,
            period_end=end_date,
            totals=UsageTotalsSchema(
                api_requests=totals.get("api_requests", 0),
                api_errors=totals.get("api_errors", 0),
                projects_created=totals.get("projects_created", 0),
                tasks_created=totals.get("tasks_created", 0),
            ),
        )

    async def get_daily_usage(
        self,
        tenant: TenantPrincipal,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> DailyUsageResponse:
        """Return daily usage series for a date range (defaults to last 30 days)."""
        today = datetime.now(UTC).date()
        resolved_end = end_date or today
        resolved_start = start_date or (resolved_end - timedelta(days=29))

        if resolved_start > resolved_end:
            raise ValidationError(
                "start_date must not be after end_date.",
                details={"field": "start_date"},
            )
        if (resolved_end - resolved_start).days > 365:
            raise ValidationError(
                "Date range cannot exceed 366 days.",
                details={"field": "start_date"},
            )

        buckets: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        db_rows = await self._usage.list_range(
            tenant.org_id,
            start_date=resolved_start,
            end_date=resolved_end,
        )
        for row in db_rows:
            buckets[row.day][row.metric] += int(row.count)

        unflushed = await read_unflushed_daily_for_org(self._redis, tenant.org_id)
        for day, _, metric, count in unflushed:
            if resolved_start <= day <= resolved_end:
                buckets[day][metric] += count

        series: list[DailyUsagePoint] = []
        cursor_day = resolved_start
        while cursor_day <= resolved_end:
            day_metrics = buckets.get(cursor_day, {})
            series.append(
                DailyUsagePoint(
                    day=cursor_day,
                    api_requests=day_metrics.get("api_requests", 0),
                    api_errors=day_metrics.get("api_errors", 0),
                    projects_created=day_metrics.get("projects_created", 0),
                    tasks_created=day_metrics.get("tasks_created", 0),
                )
            )
            cursor_day += timedelta(days=1)

        return DailyUsageResponse(
            start_date=resolved_start,
            end_date=resolved_end,
            data=series,
        )

    async def get_usage_by_api_key(self, tenant: TenantPrincipal) -> UsageByApiKeyResponse:
        """Return current month usage grouped by API key (and user sessions)."""
        today = datetime.now(UTC).date()
        start_date, end_date = self._month_bounds(today)

        grouped: dict[uuid.UUID | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        db_rows = await self._usage.sum_by_api_key(
            tenant.org_id,
            start_date=start_date,
            end_date=end_date,
        )
        for key_id, metric, total in db_rows:
            grouped[key_id][metric] += total

        unflushed = await read_unflushed_daily_for_org(self._redis, tenant.org_id)
        for day, key_id, metric, count in unflushed:
            if start_date <= day <= end_date:
                grouped[key_id][metric] += count

        keys_list, _, _ = await self._api_keys.list_for_org(
            tenant.org_id,
            limit=100,
            include_revoked=True,
        )
        key_meta = {k.id: k for k in keys_list}

        items: list[ApiKeyUsageItem] = []
        for key_id, metrics in grouped.items():
            meta = key_meta.get(key_id) if key_id is not None else None
            items.append(
                ApiKeyUsageItem(
                    api_key_id=key_id,
                    name=meta.name if meta else None,
                    prefix=meta.prefix if meta else None,
                    totals=UsageTotalsSchema(
                        api_requests=metrics.get("api_requests", 0),
                        api_errors=metrics.get("api_errors", 0),
                        projects_created=metrics.get("projects_created", 0),
                        tasks_created=metrics.get("tasks_created", 0),
                    ),
                )
            )

        items.sort(key=lambda item: item.totals.api_requests, reverse=True)
        return UsageByApiKeyResponse(
            period_start=start_date,
            period_end=end_date,
            data=items,
        )

    async def get_limits(self, tenant: TenantPrincipal) -> OrganizationLimitsResponse:
        """Return plan limits alongside current live resource consumption."""
        plan = await self._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")

        now = datetime.now(UTC)
        members_count = await self._memberships.count_active_for_org(tenant.org_id)
        projects_count = await self._projects.count_for_org(tenant.org_id)
        api_keys_count = await self._api_keys.count_active_for_org(tenant.org_id, now)
        monthly_requests = await get_monthly_request_count(self._redis, tenant.org_id)

        def _item(limit_key: str, current: int) -> LimitConsumptionItem:
            max_val = int(plan.limits[limit_key])
            return LimitConsumptionItem(
                limit=max_val,
                current=current,
                remaining=max(0, max_val - current),
            )

        return OrganizationLimitsResponse(
            plan_code=plan.code,
            plan_name=plan.name,
            members=_item("members", members_count),
            projects=_item("projects", projects_count),
            api_keys=_item("api_keys", api_keys_count),
            requests_per_minute=int(plan.limits["requests_per_minute"]),
            requests_per_month=_item("requests_per_month", monthly_requests),
            webhook_endpoints=_item("webhook_endpoints", 0),
            audit_log_retention_days=int(plan.limits["audit_log_retention_days"]),
        )
