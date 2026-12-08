import uuid
from collections.abc import Awaitable
from datetime import UTC, date, datetime
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.logging import get_logger

logger = get_logger(__name__)

USAGE_METRICS: tuple[str, ...] = (
    "api_requests",
    "api_errors",
    "projects_created",
    "tasks_created",
)

_POP_USAGE_HASH_LUA = """
local data = redis.call('HGETALL', KEYS[1])
if #data > 0 then
    redis.call('DEL', KEYS[1])
end
return data
"""


def daily_hash_key(org_id: uuid.UUID, day_str: str, key_tag: str) -> str:
    """Build Redis hash key for unflushed daily usage metrics."""
    return f"usage:daily:{org_id}:{day_str}:{key_tag}"


def monthly_quota_key(org_id: uuid.UUID, month_str: str) -> str:
    """Build Redis key for an organization's monthly api_requests counter."""
    return f"usage:month:{org_id}:{month_str}"


async def record_usage_metric(
    redis: Redis,
    *,
    org_id: uuid.UUID,
    metric: str,
    amount: int = 1,
    api_key_id: uuid.UUID | None = None,
    day: date | None = None,
) -> None:
    """Increment Redis daily and monthly usage counters safely (fail-open on Redis errors)."""
    target_day = day or datetime.now(UTC).date()
    day_str = target_day.isoformat()
    key_tag = str(api_key_id) if api_key_id is not None else "user"
    h_key = daily_hash_key(org_id, day_str, key_tag)
    dirty_member = f"{org_id}:{day_str}:{key_tag}"

    try:
        pipe = redis.pipeline()
        pipe.hincrby(h_key, metric, amount)
        pipe.expire(h_key, 172800)  # 48h safety TTL
        pipe.sadd("usage:dirty", dirty_member)
        if metric == "api_requests":
            m_key = monthly_quota_key(org_id, day_str[:7])
            pipe.incrby(m_key, amount)
            pipe.expire(m_key, 3888000)  # 45 days
        await pipe.execute()
    except RedisError as exc:
        logger.error(
            "usage_metering_redis_error",
            metric=metric,
            org_id=str(org_id),
            error=str(exc),
        )


async def get_monthly_request_count(redis: Redis, org_id: uuid.UUID) -> int:
    """Read the organization's current month request count from Redis."""
    month_str = datetime.now(UTC).date().isoformat()[:7]
    try:
        raw = await redis.get(monthly_quota_key(org_id, month_str))
        return int(raw) if raw is not None else 0
    except RedisError as exc:
        logger.error("monthly_quota_redis_error", org_id=str(org_id), error=str(exc))
        return 0


async def read_unflushed_daily_for_org(
    redis: Redis,
    org_id: uuid.UUID,
) -> list[tuple[date, uuid.UUID | None, str, int]]:
    """Read unflushed Redis daily counters for an organization without resetting them."""
    entries: list[tuple[date, uuid.UUID | None, str, int]] = []
    pattern = f"usage:daily:{org_id}:*"
    try:
        keys = [k async for k in redis.scan_iter(match=pattern)]
        for full_key in keys:
            parts = str(full_key).split(":")
            if len(parts) != 5:
                continue
            _, _, _, day_str, key_tag = parts
            parsed_day = date.fromisoformat(day_str)
            api_key_id = None if key_tag == "user" else uuid.UUID(key_tag)
            raw_map = await cast(Awaitable[dict[str, str]], redis.hgetall(full_key))
            for metric, val in raw_map.items():
                count = int(val)
                if count > 0:
                    entries.append((parsed_day, api_key_id, metric, count))
    except RedisError as exc:
        logger.error("usage_read_redis_error", org_id=str(org_id), error=str(exc))
    return entries


async def pop_dirty_usage_buckets(
    redis: Redis,
) -> list[tuple[uuid.UUID, date, uuid.UUID | None, dict[str, int]]]:
    """Atomically drain unflushed usage hashes listed in usage:dirty."""
    buckets: list[tuple[uuid.UUID, date, uuid.UUID | None, dict[str, int]]] = []
    members = list(await cast(Awaitable[set[Any]], redis.smembers("usage:dirty")))
    for member in members:
        parts = str(member).split(":")
        if len(parts) != 3:
            await cast(Awaitable[int], redis.srem("usage:dirty", member))
            continue
        org_str, day_str, key_tag = parts
        h_key = daily_hash_key(uuid.UUID(org_str), day_str, key_tag)
        raw_list = list(await cast(Awaitable[list[Any]], redis.eval(_POP_USAGE_HASH_LUA, 1, h_key)))
        await cast(Awaitable[int], redis.srem("usage:dirty", member))
        if not raw_list:
            continue
        metrics: dict[str, int] = {}
        for idx in range(0, len(raw_list), 2):
            metric_name = str(raw_list[idx])
            count = int(raw_list[idx + 1])
            if count > 0:
                metrics[metric_name] = count
        if metrics:
            buckets.append(
                (
                    uuid.UUID(org_str),
                    date.fromisoformat(day_str),
                    None if key_tag == "user" else uuid.UUID(key_tag),
                    metrics,
                )
            )
    return buckets
