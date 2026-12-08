from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, cast

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import RateLimitedError, ServiceUnavailableError
from app.core.logging import get_logger
from app.core.metrics import RATE_LIMIT_REDIS_ERRORS, RATE_LIMIT_REJECTIONS

logger = get_logger(__name__)

AUTH_RATE_LIMIT_RPM = 10

_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local refill_rate = capacity / window

local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)

local vals = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(vals[1])
local last_ts = tonumber(vals[2])

if tokens == nil or last_ts == nil then
    tokens = capacity
    last_ts = now
else
    local elapsed = now - last_ts
    if elapsed > 0 then
        tokens = math.min(capacity, tokens + elapsed * refill_rate)
    end
end

local allowed = 0
if tokens >= 1.0 then
    allowed = 1
    tokens = tokens - 1.0
end

local remaining = math.floor(tokens)
local deficit_full = capacity - tokens
local reset_ts = math.ceil(now + (deficit_full / refill_rate))
local retry_after = 0
if allowed == 0 then
    retry_after = math.max(1, math.ceil((1.0 - tokens) / refill_rate))
end

redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', key, math.ceil(window * 2))

return {allowed, remaining, reset_ts, retry_after}
"""


@dataclass(frozen=True)
class RateLimitResult:
    """Outcome of a Redis token bucket check."""

    allowed: bool
    limit: int
    remaining: int
    reset_ts: int
    retry_after: int

    def to_headers(self) -> dict[str, str]:
        """Return standard X-RateLimit-* response headers."""
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(0, self.remaining)),
            "X-RateLimit-Reset": str(self.reset_ts),
        }
        if not self.allowed:
            headers["Retry-After"] = str(max(1, self.retry_after))
        return headers


async def check_token_bucket(
    redis: Redis,
    *,
    key: str,
    limit: int,
    window_seconds: int = 60,
    layer: str,
    fail_closed: bool,
) -> RateLimitResult | None:
    """Execute atomic Lua token bucket check in Redis."""
    try:
        raw = await cast(
            Awaitable[list[Any]],
            redis.eval(_TOKEN_BUCKET_LUA, 1, key, str(limit), str(window_seconds)),
        )
        allowed_int, remaining, reset_ts, retry_after = (int(x) for x in raw)
        result = RateLimitResult(
            allowed=allowed_int == 1,
            limit=limit,
            remaining=remaining,
            reset_ts=reset_ts,
            retry_after=retry_after,
        )
    except RedisError as exc:
        RATE_LIMIT_REDIS_ERRORS.labels(layer=layer).inc()
        logger.error("rate_limit_redis_error", layer=layer, error=str(exc))
        if fail_closed:
            raise ServiceUnavailableError(
                "Authentication rate limiting service is temporarily unavailable."
            ) from exc
        return None

    if not result.allowed:
        RATE_LIMIT_REJECTIONS.labels(layer=layer).inc()
        raise RateLimitedError(
            "Too many requests.",
            retry_after=result.retry_after,
            headers=result.to_headers(),
        )
    return result


async def enforce_auth_rate_limit(request: Request, redis: Redis) -> None:
    """Enforce fail-closed 10 rpm per-IP rate limit on public authentication endpoints."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        client_ip = forwarded.split(",")[0].strip()
    elif request.client is not None:
        client_ip = request.client.host
    else:
        client_ip = "unknown"

    result = await check_token_bucket(
        redis,
        key=f"rl:auth:ip:{client_ip}",
        limit=AUTH_RATE_LIMIT_RPM,
        window_seconds=60,
        layer="auth_ip",
        fail_closed=True,
    )
    if result is not None:
        request.state.rate_limit_headers = result.to_headers()
