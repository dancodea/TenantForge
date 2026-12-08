from app.core.errors import PlanLimitError
from app.core.metrics import PLAN_LIMIT_REJECTIONS
from app.models.plan import Plan

NEXT_PLAN_MAP: dict[str, str | None] = {
    "free": "pro",
    "pro": "business",
    "business": None,
}


def enforce_plan_count_limit(
    plan: Plan,
    *,
    limit_key: str,
    current_count: int,
    resource_label: str,
) -> None:
    """Raise 402 plan_limit_reached if current_count meets or exceeds the plan's limit."""
    raw_limit = plan.limits.get(limit_key)
    if raw_limit is None:
        return
    max_allowed = int(raw_limit)
    if current_count >= max_allowed:
        PLAN_LIMIT_REJECTIONS.labels(limit=limit_key).inc()
        details: dict[str, object] = {
            "limit": limit_key,
            "current": current_count,
            "max": max_allowed,
        }
        upgrade_to = NEXT_PLAN_MAP.get(plan.code)
        if upgrade_to is not None:
            details["upgrade_to"] = upgrade_to
        raise PlanLimitError(
            f"Your {plan.name} plan allows {max_allowed} {resource_label}.",
            details=details,
        )
