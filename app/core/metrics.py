from prometheus_client import Counter

RATE_LIMIT_REJECTIONS = Counter(
    "tenantforge_rate_limit_rejections_total",
    "Total requests rejected by rate limiting",
    labelnames=("layer",),
)

RATE_LIMIT_REDIS_ERRORS = Counter(
    "tenantforge_rate_limit_redis_errors_total",
    "Total Redis failures encountered during rate limiting",
    labelnames=("layer",),
)

PLAN_LIMIT_REJECTIONS = Counter(
    "tenantforge_plan_limit_rejections_total",
    "Total requests rejected due to plan limits or monthly quotas",
    labelnames=("limit",),
)

LOGIN_FAILURES = Counter(
    "tenantforge_login_failures_total",
    "Total failed login attempts",
)
